"""One connected client: connection loop, session state and what the room needs to know about it."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Dict, List, Optional, Set

from server.accounts.roles import Role
from server.consumables.items import active
from server.consumables.trade import Trade, forget
from server.game import communities
from server.net.dispatch import ROUTES
from server.net.opcodes import Incoming
from server.net.protocol import Packet, PacketReader, frame, read_frame
from server.net.security import audit
from server.shop.inventory import DEFAULT_FUR_COLOR, GUEST_CHEESE, GUEST_FRAISE, STARTING_CONSUMABLES, Inventory
from server.social import handlers as social

if TYPE_CHECKING:
    from server.funcorp.effects import Effects
    from server.game.room import Room
    from server.game.world import World

log = logging.getLogger(__name__)

GUEST_PREFIX = '*'
GUEST_NAME = GUEST_PREFIX + 'Souris'
SHAMAN_COLOR = 0x95D9D6
NO_NAME_COLOR = -1  # 0 would paint the name black
LOG_BUDGET = 5  # error lines one connection may cause, so a client can't flood the log
DEBUG_PAYLOAD_BYTES = 48


class Player:
    def __init__(self, world: World, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.world, self.reader, self.writer = world, reader, writer
        self.id = world.next_player_id()
        self.name = GUEST_NAME
        self.room: Optional[Room] = None
        self.score = 0
        self.title = 0
        self.title_stars = 1
        self.ping_sequence = 0
        self.ping_sent_at: Optional[float] = None
        self.round_points = 0
        self.collected_bonuses: Set[int] = set()
        self.gender = 0
        self.tribulle_online = False
        self.tribe_window: Optional[bool] = None  # open: True lists offline members too
        self.soulmate = ''
        self.consumables: Dict[int, int] = dict(STARTING_CONSUMABLES)
        self.quickbar: List[int] = []
        self.trade: Optional[Trade] = None
        self.x = self.y = 0
        self.facing_right = True
        self.timed: Dict[str, List[int]] = {}
        self.paint_color: Optional[int] = None
        self.silence = 1
        self.silence_reason = ''
        self.language = 'en'
        self.community = 'en'
        self.roles: List[int] = []
        self.playtime = 0
        self.connected_at = time.monotonic()
        peer = writer.get_extra_info('peername')
        self.ip: str = peer[0] if peer else ''
        self.logged_in = False
        self.log_budget = LOG_BUDGET
        self.refusal_logged = False
        self.checking_password = False
        self.password_task: Optional[asyncio.Task] = None
        self.xp = 0
        self.skills: Dict[int, int] = {}
        self.inventory = Inventory(cheese=GUEST_CHEESE, strawberries=GUEST_FRAISE)
        self.captcha: Optional[str] = None
        self.is_dead = self.has_finished = self.has_cheese = self.is_shaman = False

    @property
    def is_guest(self) -> bool:
        return self.name.startswith(GUEST_PREFIX)

    def has_role(self, *roles: Role) -> bool:
        return Role.ADMIN in self.roles or any(role in self.roles for role in roles)

    def session_seconds(self) -> int:
        return int(time.monotonic() - self.connected_at)

    @property
    def is_playing(self) -> bool:
        return not self.is_dead and not self.has_finished

    def funcorp_effects(self) -> Optional[Effects]:
        return self.room.funcorp.get(self) if self.room else None

    @property
    def display_name(self) -> str:
        effects = self.funcorp_effects()
        return effects.nickname if effects and effects.nickname else self.name

    def reset_round_state(self) -> None:
        self.is_dead = self.has_finished = self.has_cheese = self.is_shaman = False
        self.round_points = 0
        self.collected_bonuses = set()

    def room_in_round(self, round_code: int) -> Optional[Room]:
        """The player's room if `round_code` is its current round (packets from a previous map are ignored)."""
        return self.room if self.room is not None and round_code == self.room.round_code else None

    def send(self, packet: Packet) -> None:
        self.writer.write(frame(packet))

    def join_room(self, name: str) -> None:
        forget(self)
        if self.room:
            self.room.remove_player(self)
        self.world.room(communities.room_key(name, self.community)).add_player(self)
        social.on_room_changed(self)

    def save_inventory(self) -> None:
        if not self.is_guest:
            self.world.accounts.save_inventory(self.name, self.inventory.cheese, self.inventory.strawberries,
                                            self.inventory.to_dict(self.world.catalog.fur_badges))

    def look_string(self) -> str:
        costume = active(self, 'costume')
        look = self.inventory.look_string()
        return look if costume is None else f'{costume};' + look.split(';', 1)[1]

    def player_info(self) -> bytes:
        """One entry of the player list (client: PlayerInfo); field order must match it exactly."""
        effects = self.funcorp_effects()
        fur_color = DEFAULT_FUR_COLOR if not effects or effects.fur_color is None else effects.fur_color
        name_color = NO_NAME_COLOR if not effects or effects.name_color is None else effects.name_color
        return bytes(Packet().utf(self.display_name).int(self.id).bool(self.is_shaman)
                     .byte(int(not self.is_playing)).short(self.score).byte(int(self.has_cheese))
                     .short(self.title)
                     .byte(self.title_stars)
                     .byte(self.gender)
                     .utf('')                        # avatar
                     .utf(self.look_string())
                     .bool(False)
                     .int(fur_color)
                     .int(SHAMAN_COLOR)
                     .int(0).int(name_color)
                     .raw(b'\x00'))

    async def run(self) -> None:
        throttle = self.world.throttle
        if not throttle.connect(self.ip):
            audit('connection_refused', ip=self.ip)
            self.writer.close()
            return
        login_deadline = asyncio.get_running_loop().call_later(throttle.limits.login_deadline,
                                                               self.close_if_not_logged_in)
        try:
            while True:
                self.handle(await read_frame(self.reader))
                await self.writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            login_deadline.cancel()
            throttle.disconnect(self.ip)
            self.on_disconnected()

    def on_disconnected(self) -> None:
        if self.room:
            log.info('%s disconnected', self.name)
        self.writer.close()
        if not self.is_guest:
            self.world.accounts.add_playtime(self.name, self.session_seconds())
        social.on_logout(self)
        forget(self)
        if self.room:
            self.room.remove_player(self)

    def close_if_not_logged_in(self) -> None:
        if not self.logged_in:
            self.writer.close()

    def handle(self, data: bytes) -> None:
        code, payload = (data[0], data[1]), data[2:]
        if self.logged_in and code not in Incoming.UNLOGGED and log.isEnabledFor(logging.DEBUG):
            log.debug('<- %s %d,%d %s', self.name, code[0], code[1], payload[:DEBUG_PAYLOAD_BYTES].hex())
        route = ROUTES.get(code)
        if not route:
            return
        try:
            route.handler(self, PacketReader(payload))
            if route.saves_inventory:
                self.save_inventory()
        except Exception:
            if self.may_log():
                log.exception('   %s failed for %s', route.handler.__name__, self.name)

    def may_log(self) -> bool:
        self.log_budget -= 1
        if self.log_budget == 0:
            log.warning('   %s (%s): further errors from this connection are not logged', self.name, self.ip)
        return self.log_budget > 0
