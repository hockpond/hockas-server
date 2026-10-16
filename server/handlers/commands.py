"""Chat commands."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Dict, List, Optional, Tuple

from catalog import CODE_REWARDS, REWARD_NAMES
from dispatch import handles
from gift_codes import normalize
from handlers.gameplay import kill
from handlers.login import DEFAULT_ROOM
from handlers.progression import choose_title, send_profile
from messages import broadcast_translated, send_message, send_translated
from opcodes import Incoming, Outgoing
from protocol import Packet, PacketReader
from roles import Role
from security import audit
import tribe
import tribes
from room import BAN_VOTES
from nicknames import name_key

if TYPE_CHECKING:
    from player import Player


@dataclass(frozen=True)
class Command:
    action: Callable[[Player, str], None]
    roles: Tuple[Role, ...] = ()
    allowed: Optional[Callable[[Player], bool]] = None  # who may use it besides `roles`


COMMANDS: Dict[str, Command] = {}
CLIENT_COMMANDS = ('help', 'code', 'room', 'salonauto', 'roominfo', 'version', 'clavier', 'fullscreen', 'menu', 'music',
                   'nosouris', 'w', 'c', 't', 'tc', 'silence', 'silence*', 'clear', 'ignore', 'chat', 'friend', 'who',
                   'font', 'fontsize')
MAX_LISTED_COMPLETIONS = 40
STAFF = (Role.MAPCREW, Role.MODERATOR)
MODERATORS = (Role.MODERATOR,)
SHOWCASE_CLOTHING = 0
SHOWCASE_SECONDS = 2.5


def command(*names: str, roles: Tuple[Role, ...] = (), allowed: Optional[Callable[[Player], bool]] = None):
    def register(action: Callable[[Player, str], None]) -> Callable[[Player, str], None]:
        for name in names:
            if name in COMMANDS:
                raise ValueError(f'/{name} is already registered')
            COMMANDS[name] = Command(action, roles, allowed)
        return action
    return register


@command('mort', 'kill', 'die')
def die(player: Player, argument: str) -> None:
    if player.room:
        kill(player, player.room, death_type=0)


def loads_house_maps(player: Player) -> bool:
    return tribe.has_house_right(player, tribes.LOAD_MAP)


@command('np', roles=STAFF, allowed=loads_house_maps)
def next_map(player: Player, argument: str) -> None:
    map_code = argument.lstrip('@')
    if not player.room:
        return
    if not map_code and player.room.is_tribe_house:
        map_code = str(player.room.house_map())
    if not map_code.isdigit():
        return send_message(player, '<R>/np @code')
    player.room.skip_to_map(int(map_code))
    send_message(player, f'<J>Map changed to <BL>@{map_code}</BL>.')


@command('npp', roles=STAFF, allowed=loads_house_maps)
def queue_map(player: Player, argument: str) -> None:
    if not player.room:
        return
    map_code = argument.lstrip('@')
    player.room.queued_map = int(map_code) if map_code.isdigit() else None
    if player.room.queued_map is None:
        broadcast_translated(player.room, 'ProchaineCarteAleatoire')
    else:
        broadcast_translated(player.room, 'ProchaineCarteAvecInfo', f'@{map_code}')


@command('ch', roles=MODERATORS, allowed=loads_house_maps)
def choose_shaman(player: Player, argument: str) -> None:
    room = player.room
    if not (room and argument):
        return
    target = next((p for p in room.players if name_key(p.name) == name_key(argument)), None)
    if not target:
        return send_message(player, f'<R>{argument} is not in this room.')
    if room.next_shaman == target.name:
        room.next_shaman = None
        broadcast_translated(room, 'PasProchaineChamane', target.name)
    else:
        room.next_shaman = target.name
        broadcast_translated(room, 'ProchaineChamane', target.name)


@command('sy', roles=MODERATORS, allowed=loads_house_maps)
def choose_sync(player: Player, argument: str) -> None:
    room = player.room
    if not room:
        return
    target = next((p for p in room.players if name_key(p.name) == name_key(argument)), None)
    room.set_sync(target or room.players[0])
    send_translated(player, 'NouveauSync')
    send_message(player, '<BV>' + room.sync_player.name)


@command('sy?', roles=MODERATORS, allowed=loads_house_maps)
def show_sync(player: Player, argument: str) -> None:
    if player.room and player.room.sync_player:
        send_translated(player, 'SyncEnCours')
        send_message(player, '<BV>' + player.room.sync_player.name)


@command('neige', roles=MODERATORS, allowed=loads_house_maps)
def snow(player: Player, argument: str) -> None:
    if player.room:
        asyncio.create_task(player.room.snow())
        send_message(player, '<J>Snow for 1 minute.')


@command('pw')
def room_password(player: Player, argument: str) -> None:
    room = player.room
    if not room:
        return
    if room.is_official or not (room.creator == name_key(player.name) or player.has_role(*STAFF)):
        return send_message(player, "<R>You can't set a password on this room.")
    room.password = argument
    send_message(player, '<J>Room password set.' if argument else '<J>Room password removed.')


@command('info')
def map_info(player: Player, argument: str) -> None:
    if player.room:
        send_message(player, f'<V>Tigrounette<N> - <BL>{player.room.map_code}<N> - <V>Vanilla')


def vote_ban(player: Player, argument: str) -> None:
    room = player.room
    target = room and next((p for p in room.players if name_key(p.name) == name_key(argument)), None)
    if not target or target is player or player.is_guest:
        return
    if room.owner_name() == name_key(player.name):
        votes_needed = 1
    else:
        votes_needed = BAN_VOTES
    voters = room.ban_votes.setdefault(name_key(target.name), set())
    voters.add(player.name.lower())
    if len(voters) < votes_needed:
        send_message(player, f'<J>Vote to ban <V>{target.name}</V>: {len(voters)}/{votes_needed}.')
    else:
        room.ban(target.name)
        room.broadcast(Packet(Outgoing.MESSAGE).utf(
            f'<font color="#009D9D">[•]</font> <font color="#6C77C1">{target.name} o/</font>'))
        target.join_room(DEFAULT_ROOM)


def go_to_mode(mode: str) -> Callable[[Player, str], None]:
    def go(player: Player, argument: str) -> None:
        player.join_room(f'{mode}1')
    go.__name__ = f'go_to_{mode}'
    return go


for mode in ('vanilla', 'survivor', 'racing', 'bootcamp', 'defilante'):
    command(mode)(go_to_mode(mode))


@command('profil', 'profile', 'perfil', 'profiel')
def profile(player: Player, argument: str) -> None:
    send_profile(player, argument or player.name)


@command('titre', 'title', 'titel', 'titulo')
def title(player: Player, argument: str) -> None:
    if argument.isdigit() and not player.is_guest:
        choose_title(player, int(argument))


def show_item(player: Player, item_id: int) -> None:
    if player.room:
        player.room.broadcast(Packet(Outgoing.SHOWCASE_ITEM).int(player.id).byte(SHOWCASE_CLOTHING).int(item_id))


@command('codecadeau')
def redeem_gift_code(player: Player, argument: str) -> None:
    if player.is_guest:
        return send_message(player, '<R>Create an account to use a code.')
    gift_codes = player.world.gift_codes
    code = gift_codes.get(argument)
    if not code or code.redeemed_by:
        audit('gift_code_refused', account=player.name, code=normalize(argument)[:32], used=bool(code))
        return send_message(player, '<R>Invalid code.' if not code else '<R>This code has already been used.')
    clothing = player.inventory.clothing
    items = [item_id for item_id in CODE_REWARDS[code.reward] if item_id not in clothing]
    if not items:
        return send_message(player, '<R>You already have every item of this code.')
    if not gift_codes.redeem(code.code, player.name):
        return send_message(player, '<R>This code has already been used.')
    for item_id in items:
        clothing[item_id] = None
    player.save_inventory()
    loop = asyncio.get_running_loop()
    for position, item_id in enumerate(items):
        loop.call_later(position * SHOWCASE_SECONDS, show_item, player, item_id)
    audit('gift_code_redeemed', account=player.name, code=code.code, reward=code.reward)
    send_message(player, f'<J>Code accepted! Your {REWARD_NAMES[code.reward]} items are in the shop.')


@command('ping')
def ping(player: Player, argument: str) -> None:
    player.ping_sequence = (player.ping_sequence + 1) % 128
    player.ping_sent_at = time.monotonic()
    player.send(Packet(Outgoing.PING).byte(player.ping_sequence).bool(True))


@handles(Incoming.PING_ECHO)
def on_ping_echo(player: Player, packet: PacketReader) -> None:
    if player.ping_sent_at is not None and packet.byte() == player.ping_sequence:
        milliseconds = round((time.monotonic() - player.ping_sent_at) * 1000)
        player.ping_sent_at = None
        send_message(player, f'<BL>Ping : <V>{milliseconds}</V> ms')


@command('time', 'temps')
def play_time(player: Player, argument: str) -> None:
    if player.is_guest:
        return
    minutes, seconds = divmod(player.playtime + player.session_seconds(), 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    send_translated(player, 'TempsDeJeu', days, hours, minutes, seconds)


def list_online_staff(player: Player, role: Role, online_key: str, offline_key: str) -> None:
    names = sorted(p.name for p in player.world.players() if role in p.roles)
    if names:
        send_translated(player, online_key)
        send_message(player, '<BV>' + ', '.join(names))
    else:
        send_translated(player, offline_key)


@command('mod')
def online_moderators(player: Player, argument: str) -> None:
    list_online_staff(player, Role.MODERATOR, 'ModoEnLigne', 'ModoPasEnLigne')


@command('mapcrew')
def online_mapcrew(player: Player, argument: str) -> None:
    list_online_staff(player, Role.MAPCREW, 'MapcrewEnLigne', 'MapcrewPasEnLigne')


def can_use(player: Player, entry: Command) -> bool:
    return not entry.roles or player.has_role(*entry.roles) or bool(entry.allowed and entry.allowed(player))


def available_commands(player: Player) -> List[str]:
    return sorted({name for name, entry in COMMANDS.items() if can_use(player, entry)} | set(CLIENT_COMMANDS))


@handles(Incoming.COMPLETE_COMMAND)
def on_complete_command(player: Player, packet: PacketReader) -> None:
    prefix = packet.utf().strip().lstrip('/').lower()
    matches = [name for name in available_commands(player) if name.startswith(prefix)]
    if len(matches) == 1:
        player.send(Packet(Outgoing.COMPLETED_COMMAND).utf(matches[0]))
    elif matches:
        shown = '  '.join('/' + name for name in matches[:MAX_LISTED_COMPLETIONS])
        send_message(player, '<BL>' + shown + ('  ...' if len(matches) > MAX_LISTED_COMPLETIONS else ''))


@handles(Incoming.COMMAND)
def on_command(player: Player, packet: PacketReader) -> None:
    name, _, argument = packet.utf().strip().lstrip('/').partition(' ')
    entry = COMMANDS.get(name.lower())
    if entry and can_use(player, entry):
        entry.action(player, argument.strip())
