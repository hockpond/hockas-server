"""Connection setup, login (account or guest), captcha and account creation."""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import time
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Set

from server.accounts import captcha
from server.accounts.nicknames import base_name
from server.accounts.store import EmailTaken, NameTaken
from server.consumables.items import send_inventory
from server.game import communities
from server.game.player import GUEST_NAME, GUEST_PREFIX
from server.game.room import DEFAULT_ROOM
from server.net.dispatch import handles
from server.net.opcodes import Incoming, LoginResult, Outgoing
from server.net.protocol import Packet, PacketReader, legacy_packet
from server.net.security import audit
from server.progression.handlers import send_level, send_skills
from server.progression.rewards import account_titles
from server.progression.rules import STARTING_TITLE
from server.shop.handlers import send_fur_preload, send_promotions
from server.shop.inventory import Inventory
from server.social import handlers as social
from server.tribes.house import may_enter

if TYPE_CHECKING:
    from server.game.player import Player

log = logging.getLogger(__name__)

NAME_PATTERN = re.compile(r'[A-Za-z][A-Za-z0-9]*(_[A-Za-z0-9]+){0,3}')
MIN_NAME, MAX_NAME = 3, 12
MAX_EMAIL = 100
MAX_CLIENT_ERROR = 2000
MAX_GUEST_SUFFIX = 999


def normalize_name(name: str) -> str:
    """Same capitalisation the registration form applies (client: RegistrationWindow.validateAccountForm)."""
    return name[:1].upper() + name[1:].lower()


def valid_name(name: str) -> bool:
    return MIN_NAME <= len(name) <= MAX_NAME and NAME_PATTERN.fullmatch(name) is not None


def guest_name(requested: str, taken: Set[str]) -> str:
    """Guests always get the `*` prefix so they can't pose as an account; duplicates get `_2`, `_3`..."""
    base = GUEST_PREFIX + requested.lstrip(GUEST_PREFIX) if requested.strip(GUEST_PREFIX) else GUEST_NAME
    candidates = [base] + [f'{base}_{suffix}' for suffix in range(2, MAX_GUEST_SUFFIX)]
    return next(name for name in candidates if name not in taken)


def send_login_result(player: Player, result: int, info: str = '') -> None:
    player.send(Packet(Outgoing.LOGIN_RESULT).byte(result).utf(info).utf(''))


def load_account(player: Player, name: str) -> None:
    account = player.world.accounts.get(name)
    assert account is not None
    player.name = account.full_name
    player.inventory = Inventory.from_saved(account.shop_cheese, account.shop_fraise, account.items)
    player.xp, player.title, player.skills = account.xp, account.title, account.skills
    player.gender, player.roles, player.playtime = account.gender, account.roles, account.playtime
    player.soulmate = player.world.accounts.soulmate(name) or ''
    player.consumables, player.quickbar, player.timed = account.consumables, account.quickbar, account.timed
    titles = account_titles(account, player.roles)
    if player.title not in titles:
        player.title = STARTING_TITLE
    player.title_stars = titles[player.title]


def send_login_ok(player: Player, registered: bool) -> None:
    login_ok = Packet(Outgoing.LOGIN_OK).int(player.id).utf(player.name).int(player.playtime).byte(0).int(player.id)
    login_ok.bool(registered).byte(len(player.roles))
    for role in player.roles:
        login_ok.byte(role)
    player.send(login_ok.bool(False).short(0).short(0))


def finish_login(player: Player, name: str, registered: bool, room: str) -> None:
    player.logged_in = True
    player.name = name
    if registered:
        load_account(player, name)
    log.info('   logged in: %s%s', player.name, '' if registered else ' (guest)')
    player.connected_at = time.monotonic()
    send_login_ok(player, registered)
    player.send(Packet(Outgoing.UNLOCKED_EMOJIS).varint(0))
    send_fur_preload(player)
    if registered:
        send_skills(player, False)
        send_level(player)
    player.send(Packet(Outgoing.SERVER_TIME).int(int(time.time())))
    send_promotions(player)
    if not may_enter(player, communities.room_key(room, player.community)):
        room = DEFAULT_ROOM
    player.join_room(room)
    social.on_login(player)
    send_inventory(player)


@handles(Incoming.HANDSHAKE)
def on_handshake(player: Player, packet: PacketReader) -> None:
    player.send(Packet(Outgoing.HANDSHAKE_OK).int(1).utf('en').utf('en').int(0).bool(False))
    social.on_handshake(player)


@handles(Incoming.LANGUAGE)
def on_language(player: Player, packet: PacketReader) -> None:
    language = communities.find(packet.utf()) or communities.DEFAULT
    player.language, player.community = language.code, language.community
    player.send(
        Packet(Outgoing.LANGUAGE_OK)
        .utf(language.code)
        .utf(language.flag)
        .bool(language.right_to_left)
        .bool(True)
        .utf('')
    )


@handles(Incoming.LANGUAGE_LIST)
def on_language_list(player: Player, packet: PacketReader) -> None:
    reply = Packet(Outgoing.LANGUAGE_LIST).short(len(communities.LANGUAGES))
    for language in communities.LANGUAGES:
        reply.utf(language.code).utf(language.label).utf(language.flag)
    player.send(reply)


@handles(Incoming.CLIENT_ERROR)
def on_client_error(player: Player, packet: PacketReader) -> None:
    data = packet.data
    if player.may_log():
        report = data[data.find(b'__') :][:MAX_CLIENT_ERROR].decode('utf8', 'replace')
        log.warning('   client error after %d,%d from %s: %s', data[0], data[1], player.name, report)


async def hash_in_thread(player: Player, function: Callable[..., Any], *args: Any) -> Any:
    # PBKDF2 takes ~0.25 s: on the event loop every failed login would freeze all rooms
    async with player.world.password_checks:
        return await asyncio.to_thread(function, *args)


def run_password_check(player: Player, check: Awaitable[None]) -> None:
    async def run() -> None:
        try:
            await check
        except Exception:
            log.exception('   password check failed')
        finally:
            player.checking_password = False

    player.checking_password = True
    player.password_task = asyncio.create_task(run())


@handles(Incoming.LOGIN)
def on_login(player: Player, packet: PacketReader) -> None:
    if player.room or player.checking_password:
        return
    form = packet.block()
    requested_name = form.utf()
    form.byte()
    client_hash = form.utf()
    form.utf()  # loader url
    room = form.utf() or DEFAULT_ROOM
    if not client_hash:
        return finish_login(player, guest_name(requested_name, player.world.online_names()), False, room)
    account = base_name(requested_name.strip())[:MAX_EMAIL]
    refusal = player.world.throttle.login_refusal(player.ip, account)
    if refusal:
        if not player.refusal_logged:
            player.refusal_logged = True
            audit('login_refused', account=account, ip=player.ip, reason=refusal)
        return send_login_result(player, LoginResult.WRONG_LOGIN)
    run_password_check(player, log_in(player, account, client_hash, room))


async def log_in(player: Player, account: str, client_hash: str, room: str) -> None:
    throttle = player.world.throttle
    name = await hash_in_thread(player, player.world.accounts.authenticate, account, client_hash)
    if player.writer.is_closing():
        return
    if not name:
        throttle.login_failed(player.ip, account)
        audit('login_failed', account=account, ip=player.ip)
        return send_login_result(player, LoginResult.WRONG_LOGIN)
    throttle.login_succeeded(account)
    if player.world.is_online(name):
        send_login_result(player, LoginResult.ALREADY_CONNECTED)
    elif ban := player.world.accounts.active_sanction(name, 'ban'):
        audit('login_banned', account=name, ip=player.ip)
        seconds = ban.seconds_left()
        fields = (ban.reason,) if seconds is None else (seconds * 1000, ban.reason)
        player.send(legacy_packet(Outgoing.LEGACY_BANNED_AT_LOGIN, *fields))
        player.writer.close()
    else:
        audit('login_succeeded', account=name, ip=player.ip)
        finish_login(player, name, True, room)


@handles(Incoming.REQUEST_CAPTCHA)
def on_request_captcha(player: Player, packet: PacketReader) -> None:
    send_new_captcha(player)


def send_new_captcha(player: Player) -> None:
    player.captcha = captcha.new_text()
    image = captcha.render(player.captcha)
    player.send(Packet(Outgoing.CAPTCHA).int(len(image)).raw(image))


@handles(Incoming.CREATE_ACCOUNT)
def on_create_account(player: Player, packet: PacketReader) -> None:
    if player.room or player.checking_password:
        return
    name, client_hash = normalize_name(packet.utf().strip()), packet.utf()
    email, answer = packet.utf().strip(), packet.utf()
    expected, player.captcha = player.captcha, None  # one guess per image
    if not expected or answer.upper() != expected:
        send_login_result(player, LoginResult.WRONG_CAPTCHA)
        return send_new_captcha(player)
    if not valid_name(name):
        return send_login_result(player, LoginResult.BAD_NAME)
    if not client_hash:
        return send_login_result(player, LoginResult.WRONG_LOGIN)
    if not player.world.throttle.signup_allowed(player.ip):
        audit('signup_refused', account=name, ip=player.ip)
        return send_login_result(player, LoginResult.SIGNED_UP_RECENTLY)
    run_password_check(player, sign_up(player, name, email[:MAX_EMAIL], client_hash))


async def sign_up(player: Player, name: str, email: str, client_hash: str) -> None:
    try:
        await hash_in_thread(player, player.world.accounts.create, name, email, client_hash)
    except (NameTaken, sqlite3.IntegrityError):
        return send_login_result(player, LoginResult.NAME_TAKEN, name)
    except EmailTaken:
        return send_login_result(player, LoginResult.EMAIL_TAKEN, name)
    player.world.throttle.signed_up(player.ip)
    if player.writer.is_closing():
        return
    audit('signup', account=name, ip=player.ip)
    finish_login(player, name, True, DEFAULT_ROOM)
