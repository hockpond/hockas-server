"""Connection setup, login (account or guest), captcha and account creation."""
from __future__ import annotations

import logging
import re
import time
from typing import TYPE_CHECKING

import captcha
import communities
import progress
from achievements import account_titles
from dispatch import handles
from handlers.progression import send_level, send_skills
from handlers.shop import send_fur_preload, send_promotions
from inventory import Inventory
from opcodes import Incoming, LoginResult, Outgoing
from player import GUEST_NAME, GUEST_PREFIX
from protocol import Packet, PacketReader, legacy_packet
from accounts import EmailTaken, NameTaken
import social

if TYPE_CHECKING:
    from player import Player

log = logging.getLogger(__name__)

DEFAULT_ROOM = '1'
NAME_PATTERN = re.compile(r'[A-Za-z][A-Za-z0-9]*(_[A-Za-z0-9]+){0,3}')
MIN_NAME, MAX_NAME = 3, 12
MAX_EMAIL = 100
MAX_GUEST_SUFFIX = 999


def normalize_name(name: str) -> str:
    """Same capitalisation the registration form applies (client: RegistrationWindow.validateAccountForm)."""
    return name[:1].upper() + name[1:].lower()


def valid_name(name: str) -> bool:
    return MIN_NAME <= len(name) <= MAX_NAME and NAME_PATTERN.fullmatch(name) is not None


def guest_name(requested: str, taken: set) -> str:
    """Guests always get the `*` prefix so they can't pose as an account; duplicates get `_2`, `_3`..."""
    base = GUEST_PREFIX + requested.lstrip(GUEST_PREFIX) if requested.strip(GUEST_PREFIX) else GUEST_NAME
    return next(name for name in [base] + [f'{base}_{i}' for i in range(2, MAX_GUEST_SUFFIX)] if name not in taken)


def send_login_result(player: Player, result: int, info: str = '') -> None:
    player.send(Packet(Outgoing.LOGIN_RESULT).byte(result).utf(info).utf(''))


def finish_login(player: Player, name: str, registered: bool, room: str) -> None:
    player.name = name
    if registered:
        account = player.world.accounts.get(name)
        assert account is not None
        player.name = account.full_name
        player.inventory = Inventory.from_saved(account.shop_cheese, account.shop_fraise, account.items)
        player.xp, player.title, player.skills = account.xp, account.title, account.skills
        player.gender, player.roles, player.playtime = account.gender, account.roles, account.playtime
        titles = account_titles(account, player.roles)
        if player.title not in titles:
            player.title = progress.STARTING_TITLE
        player.title_stars = titles[player.title]
    log.info('   logged in: %s%s', player.name, '' if registered else ' (guest)')
    player.connected_at = time.monotonic()
    login_ok = Packet(Outgoing.LOGIN_OK).int(player.id).utf(player.name).int(player.playtime).byte(0).int(player.id)
    login_ok.bool(registered).byte(len(player.roles))
    for role in player.roles:
        login_ok.byte(role)
    player.send(login_ok.bool(False).short(0).short(0))
    player.send(Packet(Outgoing.UNLOCKED_EMOJIS).varint(0))
    send_fur_preload(player)
    if registered:
        send_skills(player, False)
        send_level(player)
    player.send(Packet(Outgoing.SERVER_TIME).int(int(time.time())))
    send_promotions(player)
    player.join_room(room)
    social.on_login(player)


@handles(Incoming.HANDSHAKE)
def on_handshake(player: Player, packet: PacketReader) -> None:
    player.send(Packet(Outgoing.HANDSHAKE_OK).int(1).utf('en').utf('en').int(0).bool(False))
    social.on_handshake(player)


@handles(Incoming.LANGUAGE)
def on_language(player: Player, packet: PacketReader) -> None:
    language = communities.find(packet.utf()) or communities.DEFAULT
    player.language, player.community = language.code, language.community
    player.send(Packet(Outgoing.LANGUAGE_OK).utf(language.code).utf(language.flag).bool(language.right_to_left)
                .bool(True).utf(''))


@handles(Incoming.LANGUAGE_LIST)
def on_language_list(player: Player, packet: PacketReader) -> None:
    reply = Packet(Outgoing.LANGUAGE_LIST).short(len(communities.LANGUAGES))
    for language in communities.LANGUAGES:
        reply.utf(language.code).utf(language.label).utf(language.flag)
    player.send(reply)


@handles(Incoming.CLIENT_ERROR)
def on_client_error(player: Player, packet: PacketReader) -> None:
    data = packet.data
    log.info('   client error after %d,%d: %s', data[0], data[1], data[data.find(b'__'):].decode('utf8', 'replace'))


@handles(Incoming.LOGIN)
def on_login(player: Player, packet: PacketReader) -> None:
    if player.room:
        return
    login = packet.block()
    requested_name = login.utf()
    login.byte()
    client_hash = login.utf()
    login.utf()  # loader url
    room = login.utf() or DEFAULT_ROOM
    if not client_hash:
        return finish_login(player, guest_name(requested_name, player.world.online_names()), False, room)
    name = player.world.accounts.authenticate(requested_name.strip(), client_hash)
    if not name:
        log.info('   login failed: %s', requested_name)
        send_login_result(player, LoginResult.WRONG_LOGIN)
    elif player.world.is_online(name):
        send_login_result(player, LoginResult.ALREADY_CONNECTED)
    elif ban := player.world.accounts.active_sanction(name, 'ban'):
        log.info('   banned: %s', name)
        seconds = ban.seconds_left()
        fields = (ban.reason,) if seconds is None else (seconds * 1000, ban.reason)
        player.send(legacy_packet(Outgoing.LEGACY_BANNED_AT_LOGIN, *fields))
        player.writer.close()
    else:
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
    if player.room:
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
    try:
        player.world.accounts.create(name, email[:MAX_EMAIL], client_hash)
    except NameTaken:
        return send_login_result(player, LoginResult.NAME_TAKEN, name)
    except EmailTaken:
        return send_login_result(player, LoginResult.EMAIL_TAKEN, name)
    log.info('   account created: %s', name)
    finish_login(player, name, True, DEFAULT_ROOM)
