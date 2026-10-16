# server/accounts/login.py

**What this file does.** It handles everything a client does before it is "in the game": the first handshake, picking
a language, sending client crash reports, logging in (as a guest or with an account), asking for a captcha image and
creating a new account. When a login succeeds it loads the account into the `Player` object and sends the burst of
packets the client needs to show the game (login OK, skills, level, server time, shop promotions, room, friends,
inventory). Password checks are slow on purpose, so they run in a background thread to keep the server responsive.

## Where it fits

| Who | How |
|---|---|
| `server/app.py` | imports `server.accounts.login` (in `HANDLER_MODULES`) so the `@handles` decorators register the packet handlers |
| `server/game/player.py` | `Player.handle` looks the incoming code up in `ROUTES` and calls the handlers below |
| `tests/test_login_rules.py` | unit tests for `valid_name`, `normalize_name`, `guest_name` |
| `tests/test_logs.py` | checks login log/audit output |
| most `tests/test_*.py` | log in through these handlers via the fake clients in `tests/support.py` |

Depends on (all real imports): `accounts/captcha.py`, `accounts/nicknames.py` (`base_name`),
`accounts/store.py` (`NameTaken`, `EmailTaken`), `consumables/items.py` (`send_inventory`), `game/communities.py`,
`game/player.py` (guest name constants), `game/room.py` (`DEFAULT_ROOM`), `net/dispatch.py`, `net/opcodes.py`,
`net/protocol.py`, `net/security.py` (`audit`), `progression/handlers.py`, `progression/rewards.py`,
`progression/rules.py`, `shop/handlers.py`, `shop/inventory.py`, `social/handlers.py`, `tribes/house.py`.

```mermaid
flowchart TD
    app[app.py imports module] --> login[accounts/login.py]
    player[game/player.py Player.handle] -->|ROUTES| login
    login --> store[accounts/store.py Accounts]
    login --> sec[net/security.py throttle + audit]
    login --> prog[progression handlers/rewards/rules]
    login --> shop[shop handlers/inventory]
    login --> social[social/handlers.py]
    login --> room[Player.join_room]
```

## Key ideas

| Term | Meaning |
|---|---|
| **Packet code** | Every message starts with two bytes `(category, code)`, e.g. login is `(26, 8)`. `@handles(code)` maps a code to a function. |
| **`PacketReader`** | Reads fields in order from a payload: `.utf()` = 2-byte length + UTF-8 text, `.byte()`, `.block()` (see below). |
| **`Packet`** | Outgoing builder: `.int()` 4 bytes, `.short()` 2 bytes, `.byte()`, `.bool()`, `.utf()`, `.varint()`, `.raw()`; each returns the packet so calls chain. |
| **varint** | A variable-length integer: 7 bits of value per byte, the top bit says "more bytes follow" (also called LEB128). `.varint(0)` is a single `0x00` byte. |
| **Block** | The client wraps the login form with `writeXxteaBlock`: a short count followed by `count` 4-byte words. XXTEA encryption is off in the client build this server targets, so `.block()` just returns the inner bytes. |
| **Legacy packet** | Older text protocol: packet `(1, 1)` with one string of `\x01`-separated fields. |
| **Guest** | Player without an account; name starts with `*` (e.g. `*Souris`). |
| **Client hash** | The client never sends the raw password: it sends a salted SHA-256 of it. That hash is still password-equivalent, so the store stretches it again with PBKDF2 (see `store.py`). Empty hash = guest login. |
| **Captcha** | A small image with random letters shown on the sign-up form, to slow down bots. |
| **Throttle** | `world.throttle` (`net/security.py`) counts failed logins per account and per IP and sign-ups per IP, and refuses when limits are hit. |
| **asyncio task** | A coroutine scheduled to run concurrently on the event loop (`asyncio.create_task`). The handler returns immediately; the task finishes later. |
| **`asyncio.to_thread`** | Runs a normal (blocking) function in a worker thread and lets the event loop keep serving other players meanwhile. |
| **Semaphore** | `world.password_checks` is an `asyncio.Semaphore(2)`: at most 2 password hashes run at the same time; others wait. |
| **Tribulle** | The game's sub-protocol for social features (friends, tribes, whispers), packet `(60, 3)`. |
| **Community** | The language group of a player (`en`, `br`, ...); room names are prefixed by it. |

## Walkthrough

### Line 1 — module docstring

```python
"""Connection setup, login (account or guest), captcha and account creation."""
```

- Summary of the module.

### Lines 3–10 — standard library imports

```python
from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import time
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Set
```

- `asyncio` for the background password tasks, `logging` for server logs, `re` for the name pattern, `sqlite3` to catch `IntegrityError`, `time` for the server time packet and connection time.
- `TYPE_CHECKING` and the typing helpers are for hints only.

### Lines 12–29 — project imports

```python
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
```

- Each import is used once or twice below; see *Where it fits* for the list. `social` is imported as a module (`social.on_login(...)`) to keep call sites explicit.

### Lines 31–34 — type-only import and logger

```python
if TYPE_CHECKING:
    from server.game.player import Player

log = logging.getLogger(__name__)
```

- `Player` is only used in hints; the real `game.player` import on line 17 is only for the guest name constants.
- `log` is the module logger `server.accounts.login`.

### Lines 36–40 — limits

```python
NAME_PATTERN = re.compile(r'[A-Za-z][A-Za-z0-9]*(_[A-Za-z0-9]+){0,3}')
MIN_NAME, MAX_NAME = 3, 12
MAX_EMAIL = 100
MAX_CLIENT_ERROR = 2000
MAX_GUEST_SUFFIX = 999
```

- `NAME_PATTERN`: starts with a letter, then letters/digits, then up to 3 groups of `_` + letters/digits. So `Bob_the_cat` is fine, `_Bob`, `Bob__x` and `Bob_` are not.
- `MIN_NAME, MAX_NAME = 3, 12`: account name length.
- `MAX_EMAIL = 100`: login names/emails and sign-up emails are cut to 100 characters.
- `MAX_CLIENT_ERROR = 2000`: at most 2 000 bytes of a client crash report are logged.
- `MAX_GUEST_SUFFIX = 999`: duplicate guest names get `_2` up to `_998`.

### Lines 43–45 — `normalize_name`

```python
def normalize_name(name: str) -> str:
    """Same capitalisation the registration form applies (client: RegistrationWindow.validateAccountForm)."""
    return name[:1].upper() + name[1:].lower()
```

- First letter upper case, rest lower case (`mcDONALD` -> `Mcdonald`), matching what the client registration form does, so the stored name looks like what the user saw.

### Lines 48–49 — `valid_name`

```python
def valid_name(name: str) -> bool:
    return MIN_NAME <= len(name) <= MAX_NAME and NAME_PATTERN.fullmatch(name) is not None
```

- True when the length is 3–12 and the whole string matches `NAME_PATTERN` (`fullmatch`, not `match`, so trailing junk fails).

### Lines 52–56 — `guest_name`

```python
def guest_name(requested: str, taken: Set[str]) -> str:
    """Guests always get the `*` prefix so they can't pose as an account; duplicates get `_2`, `_3`..."""
    base = GUEST_PREFIX + requested.lstrip(GUEST_PREFIX) if requested.strip(GUEST_PREFIX) else GUEST_NAME
    candidates = [base] + [f'{base}_{suffix}' for suffix in range(2, MAX_GUEST_SUFFIX)]
    return next(name for name in candidates if name not in taken)
```

- Line 54: if the requested name is only `*` characters (or empty), use the default `*Souris`; otherwise strip leading `*` and add exactly one (`Bob` -> `*Bob`, `**Bob` -> `*Bob`). This way a guest can never take a registered name (registered names never start with `*`).
- Line 55: candidate list `[*Bob, *Bob_2, ..., *Bob_998]`.
- Line 56: first candidate not already online (`taken` = `world.online_names()`).

### Lines 59–60 — `send_login_result`

```python
def send_login_result(player: Player, result: int, info: str = '') -> None:
    player.send(Packet(Outgoing.LOGIN_RESULT).byte(result).utf(info).utf(''))
```

- Packet `LOGIN_RESULT` (26, 12): `byte` result code (`LoginResult`: 1 already connected, 2 wrong login, 3 name taken, 4 bad name, 5 signed up recently, 7 wrong captcha, 10 email taken), `utf` extra info (e.g. the name), and an empty `utf`.

### Lines 63–75 — `load_account`

```python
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
```

- Copies the saved account into the live `Player`.
- Line 64–65: read the row; the `assert` says the caller already proved the account exists.
- Line 66: the displayed name includes the tag (`Bob#1234`, or a staff tag like `#0001` for admins).
- Line 67: rebuild the shop wallet and wardrobe from the saved cheese, strawberries (`fraise`) and items JSON.
- Lines 68–71: copy XP, title, skills, gender, roles, playtime, soulmate (from a JOIN query, empty if single), consumables, quickbar and timed items.
- Lines 72–75: if the saved title is no longer owned, reset to the starting title; then set the title's star count.

### Lines 78–83 — `send_login_ok`

```python
def send_login_ok(player: Player, registered: bool) -> None:
    login_ok = Packet(Outgoing.LOGIN_OK).int(player.id).utf(player.name).int(player.playtime).byte(0).int(player.id)
    login_ok.bool(registered).byte(len(player.roles))
    for role in player.roles:
        login_ok.byte(role)
    player.send(login_ok.bool(False).short(0).short(0))
```

- `LOGIN_OK` (26, 2): `int` player id, `utf` name, `int` playtime, `byte 0`, `int` player id again, `bool` registered, `byte` role count followed by one `byte` per role, then `bool False`, `short 0`, `short 0`.
- The meaning of the constant fields is not named in this repo; they are what the client expects.

### Lines 86–105 — `finish_login`

```python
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
```

- The common end of guest login, account login and sign-up.
- Lines 87–88: mark the connection as logged in (the timer started in `Player.run` calls `close_if_not_logged_in`, which now does nothing) and set the name.
- Lines 89–90: registered players get their saved data.
- Line 91: log line, e.g. `logged in: *Bob (guest)`.
- Line 92: start of the session, later used to add playtime on disconnect.
- Line 93: `LOGIN_OK`.
- Line 94: `UNLOCKED_EMOJIS` (144, 44) with a varint 0 = no emojis.
- Line 95: fur preload list for the shop.
- Lines 96–98: registered players get their skill list (tree closed) and level bar.
- Line 99: `SERVER_TIME` (28, 2) with the Unix time.
- Line 100: shop promotions.
- Lines 101–102: if the requested room is a tribe house the player may not enter, fall back to the default room `1`.
- Line 103: join the room (sends the map etc.).
- Line 104: Tribulle login info (friends list, ignore list, tribe) and "friend connected" notices.
- Line 105: consumables inventory.

### Lines 108–111 — `on_handshake` (28, 1)

```python
@handles(Incoming.HANDSHAKE)
def on_handshake(player: Player, packet: PacketReader) -> None:
    player.send(Packet(Outgoing.HANDSHAKE_OK).int(1).utf('en').utf('en').int(0).bool(False))
    social.on_handshake(player)
```

- First packet of a connection. Answers `HANDSHAKE_OK` (26, 3) with `int 1`, `utf "en"` twice, `int 0`, `bool False` (field meanings not named in the code), then the Tribulle version packet.
- The handshake payload (client version, key...) is not read.

### Lines 114–125 — `on_language` (176, 1)

```python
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
```

- Reads a language code; unknown codes fall back to the default language. Sets the player's language and community.
- Answers `LANGUAGE_OK` (176, 5): code, flag, right-to-left flag, `bool True`, empty string.

### Lines 128–133 — `on_language_list` (176, 2)

```python
@handles(Incoming.LANGUAGE_LIST)
def on_language_list(player: Player, packet: PacketReader) -> None:
    reply = Packet(Outgoing.LANGUAGE_LIST).short(len(communities.LANGUAGES))
    for language in communities.LANGUAGES:
        reply.utf(language.code).utf(language.label).utf(language.flag)
    player.send(reply)
```

- `LANGUAGE_LIST` (176, 6): `short` count, then code, label and flag for every supported language.

### Lines 136–141 — `on_client_error` (28, 4)

```python
@handles(Incoming.CLIENT_ERROR)
def on_client_error(player: Player, packet: PacketReader) -> None:
    data = packet.data
    if player.may_log():
        report = data[data.find(b'__') :][:MAX_CLIENT_ERROR].decode('utf8', 'replace')
        log.warning('   client error after %d,%d from %s: %s', data[0], data[1], player.name, report)
```

- The client reports an ActionScript error. `player.may_log()` decrements a per-connection budget so a broken client cannot flood the log.
- Line 140: the report starts at the first `__` in the payload; at most 2 000 bytes are kept and decoded leniently (the `replace` error mode turns invalid bytes into the U+FFFD replacement character).
- Line 141: the first two payload bytes are logged as `%d,%d` (presumably the packet code that crashed the client).

### Lines 144–147 — `hash_in_thread`

```python
async def hash_in_thread(player: Player, function: Callable[..., Any], *args: Any) -> Any:
    # PBKDF2 takes ~0.25 s: on the event loop every failed login would freeze all rooms
    async with player.world.password_checks:
        return await asyncio.to_thread(function, *args)
```

- Runs a blocking store function (`authenticate` or `create`, both do PBKDF2 at 600 000 rounds, about 0.25 s) in a worker thread.
- The semaphore limits concurrent hashes server-wide (2), so a burst of logins cannot use every CPU core.

### Lines 150–160 — `run_password_check`

```python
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
```

- Starts the given coroutine (`log_in` or `sign_up`) as an asyncio task and returns immediately.
- Lines 152–157: the inner wrapper logs any unexpected exception (otherwise it would be lost in the task) and always clears `checking_password`.
- Line 159: set the flag *before* scheduling so a second login packet sent immediately is ignored.
- Line 160: the task is stored on the player (keeping a reference stops asyncio from garbage-collecting a running task; nothing in the repo cancels it).

### Lines 163–172 — `on_login` (26, 8): read the form

```python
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
```

- Line 165: ignore if already in a room (already logged in) or if a password check is running.
- Line 167: unwrap the block.
- Lines 168–172: requested name (or email), one unused byte, the client password hash, the loader URL (ignored), and the room to join (default `1`).

### Lines 173–174 — `on_login`: guest path

```python
    if not client_hash:
        return finish_login(player, guest_name(requested_name, player.world.online_names()), False, room)
```

- Empty hash = guest. Pick a free `*Name` and finish immediately (no hashing, no throttle).

### Lines 175–182 — `on_login`: account path

```python
    account = base_name(requested_name.strip())[:MAX_EMAIL]
    refusal = player.world.throttle.login_refusal(player.ip, account)
    if refusal:
        if not player.refusal_logged:
            player.refusal_logged = True
            audit('login_refused', account=account, ip=player.ip, reason=refusal)
        return send_login_result(player, LoginResult.WRONG_LOGIN)
    run_password_check(player, log_in(player, account, client_hash, room))
```

- Line 175: strip spaces and any `#0000` tag, cut to 100 chars. This string may be a name or an email.
- Lines 176–181: ask the throttle whether this IP or account is blocked. If so, write one audit line per connection (`refusal_logged`) and answer "wrong login" (no hint that it is a lock).
- Line 182: otherwise start the slow check in the background.

### Lines 185–193 — `log_in`: check the password

```python
async def log_in(player: Player, account: str, client_hash: str, room: str) -> None:
    throttle = player.world.throttle
    name = await hash_in_thread(player, player.world.accounts.authenticate, account, client_hash)
    if player.writer.is_closing():
        return
    if not name:
        throttle.login_failed(player.ip, account)
        audit('login_failed', account=account, ip=player.ip)
        return send_login_result(player, LoginResult.WRONG_LOGIN)
```

- Line 187: `Accounts.authenticate` in a thread; returns the stored name (correct capitalisation) or `None`.
- Lines 188–189: the client may have disconnected during the 0.25 s; then do nothing.
- Lines 190–193: wrong name or password: count the failure (may lock the account or IP), audit it, answer "wrong login".

### Lines 194–205 — `log_in`: success branches

```python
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
```

- Line 194: reset the failure counter for this account.
- Lines 195–196: the account is already connected on another connection: refuse with "already connected" (the existing session is kept).
- Lines 197–202: an active ban: audit, send the legacy `BANNED_AT_LOGIN` (26, 18) with either `(reason)` for a permanent ban or `(milliseconds left, reason)` for a temporary one, then close the connection. `:=` (walrus) assigns `ban` and tests it in one step.
- Lines 203–205: otherwise audit and finish the login, joining the requested room.

### Lines 208–216 — captcha

```python
@handles(Incoming.REQUEST_CAPTCHA)
def on_request_captcha(player: Player, packet: PacketReader) -> None:
    send_new_captcha(player)


def send_new_captcha(player: Player) -> None:
    player.captcha = captcha.new_text()
    image = captcha.render(player.captcha)
    player.send(Packet(Outgoing.CAPTCHA).int(len(image)).raw(image))
```

- `on_request_captcha` (26, 20) just calls `send_new_captcha`.
- `send_new_captcha`: generate random text, store it on the player, render it to image bytes (`captcha.render`) and send `CAPTCHA` (26, 20) as `int` length + raw image bytes.

### Lines 219–236 — `on_create_account` (26, 7)

```python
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
```

- Line 221: same guard as login.
- Lines 223–224: read name (trimmed, normalised), password hash, email (trimmed) and the captcha answer.
- Line 225: take the expected answer and clear it in one line: each image allows exactly one guess.
- Lines 226–228: no captcha requested, or wrong answer (case-insensitive): "wrong captcha" plus a fresh image.
- Lines 229–230: name fails the rules: "bad name".
- Lines 231–232: empty password hash: "wrong login".
- Lines 233–235: too many sign-ups from this IP recently (3 per window by default; private/local IPs are exempt): audit and "signed up recently".
- Line 236: create the account in the background; email cut to 100 chars.

### Lines 239–250 — `sign_up`

```python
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
```

- Line 241: `Accounts.create` in a thread (it hashes the password).
- Lines 242–243: name taken. `sqlite3.IntegrityError` is also caught for the race where two sign-ups insert the same name at once and the UNIQUE/PRIMARY KEY constraint fires.
- Lines 244–245: email already used.
- Line 246: count the sign-up against the IP.
- Lines 247–248: if the client left meanwhile, stop (the account exists anyway).
- Lines 249–250: audit and log straight into the default room.

## How it behaves at runtime

A registered player logs in:

```mermaid
sequenceDiagram
    participant C as Client
    participant L as login.py (event loop)
    participant T as Worker thread
    participant DB as accounts.db
    C->>L: (28,1) handshake
    L->>C: HANDSHAKE_OK + Tribulle version
    C->>L: (176,1) language "en"
    L->>C: LANGUAGE_OK
    C->>L: (26,8) login block: name, hash, room
    L->>L: throttle.login_refusal() -> ''
    L->>T: run_password_check: authenticate(name, hash)
    Note over L: handler returns, other players keep playing
    T->>DB: SELECT salt, password; PBKDF2 600k rounds
    T-->>L: "Bob"
    L->>L: not online, no active ban
    L->>C: LOGIN_OK, emojis, fur preload, SKILLS, LEVEL, SERVER_TIME, promotions
    L->>C: room join packets, Tribulle info, inventory
```

A guest skips the thread entirely: empty hash -> `guest_name` -> `finish_login`.

## Gotchas

- **Handlers do not require login.** Nothing in this file (or `Player.handle`) blocks game packets before login; other handlers rely on the default name `*Souris` making `player.is_guest` true. `Incoming.UNLOGGED` only controls which packets are *excluded from debug logging* (it contains `LOGIN` and `CREATE_ACCOUNT` so password hashes are never logged).
- **Login responses are uniform on purpose**: wrong password, unknown name and throttled account all return "wrong login".
- **Guest names are not validated** here beyond the `*` prefix (no length or character check in this file).
- If 997 copies of a guest name are online, `next()` in `guest_name` raises `StopIteration`; `Player.handle` would log it.
- `on_client_error`: if the payload has no `__`, `find` returns `-1` and only the last byte is logged; a payload shorter than 2 bytes raises `IndexError` (caught and logged by `Player.handle`).
- An email that races into the UNIQUE email constraint surfaces as `IntegrityError` and is reported as "name taken", not "email taken".
- `sign_up` counts the sign-up only after success; failed attempts (taken names) do not consume the IP quota.
- The "already connected" check happens *after* the expensive hash, so it only triggers with the right password.
