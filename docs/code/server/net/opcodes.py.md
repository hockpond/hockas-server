# server/net/opcodes.py

**What this file does.** It is the server's dictionary of packet codes ("opcodes"). Every packet starts with two bytes, a `(category, code)` pair, and this file gives each pair a readable name: `Incoming` for packets the client sends, `Outgoing` for packets the server sends. It also names the sub-codes of the *Tribulle* social protocol (`Tribulle`) and the error numbers of the login screen (`LoginResult`). The file contains only constants; there is no logic.

## Where it fits

| Direction | Files (verified with grep) |
|---|---|
| Depends on | nothing (no imports) |
| `Incoming` | every handler module, in `@handles(Incoming.X)`: `server/accounts/login.py`, `server/commands/{registry,player}.py`, `server/consumables/handlers.py`, `server/fashion/handlers.py`, `server/funcorp/handlers.py`, `server/game/{gameplay,room_list}.py`, `server/progression/handlers.py`, `server/shop/handlers.py`, `server/social/handlers.py`, `server/tribes/house.py`; `server/game/player.py` reads `Incoming.UNLOGGED` |
| `Outgoing` | all of the above plus `server/net/protocol.py` (`Outgoing.LEGACY`), `server/game/{messages,room}.py`, `server/consumables/{items,trade}.py`, `server/funcorp/effects.py`, `server/progression/rewards.py`, `server/social/{chat,friends,tribulle}.py`, `server/tribes/requests.py`, `server/commands/*.py` |
| `Tribulle` | `server/social/{tribulle,friends,chat,handlers}.py`, `server/tribes/requests.py` |
| `LoginResult` | `server/accounts/login.py` |
| Tests | many `tests/test_*.py` use these names to send/wait for packets; `tests/test_login_rules.py::test_every_incoming_code_is_routed` checks that every `Incoming` code has a handler |

```mermaid
flowchart LR
    O[opcodes.py] --> D["@handles(Incoming.X) in handler modules"]
    O --> P["Packet(Outgoing.X) when replying"]
    O --> T["Tribulle sub-codes in social/ and tribes/"]
    O --> L["LoginResult in accounts/login.py"]
```

## Key ideas

| Term | Meaning |
|---|---|
| Opcode / code | The first two bytes of a packet, written as a tuple `(category, code)`, e.g. `(26, 8)`. Categories group related packets (26 = login/account, 5 = room/round, 20 = shop, 31 = inventory, 60 = Tribulle, ...). |
| Incoming / Outgoing | The same pair can mean different things in each direction. `(28, 6)` is `Incoming.PING_ECHO` (client answers a ping) and `Outgoing.PING` (server sends a ping). |
| Legacy code | Codes named `LEGACY_*` are **not** packet codes. They are the codes of the old text protocol and travel *inside* packet `(1, 1)` (see `legacy_packet` in `server/net/protocol.py`). That is why `Outgoing.LEGACY_MUSIC = (26, 12)` can share digits with `Outgoing.LOGIN_RESULT = (26, 12)` without conflict. |
| Tribulle | The game's social sub-protocol (friends, whispers, chat channels, marriage, tribes). All of it travels in packet `(60, 3)`; the first field of the payload is a short "Tribulle code" from the `Tribulle` class below. |
| Tribe | The game's guilds. A tribe has ranks with rights and a "tribe house" room. |
| Shaman | A player chosen each round who can summon objects to help the other mice reach the cheese. |
| Cheese / fraises | The two shop currencies (fraises = strawberries). Cheese is also the round goal: grab the cheese, then enter the hole. |
| Plain class as namespace | These are ordinary classes holding constants, not `Enum`/`IntEnum`. `Incoming.LOGIN` is just the tuple `(26, 8)`, so it can be used directly as a dict key and in `Packet(...)`. Nothing stops two names from having the same value. |
| `frozenset` | An immutable set; fast membership tests (`code in Incoming.UNLOGGED`). |

## Walkthrough

### Lines 1–8 — `Incoming`: connection and login

```python
class Incoming:
    HANDSHAKE = (28, 1)
    LANGUAGE = (176, 1)
    LANGUAGE_LIST = (176, 2)
    CLIENT_ERROR = (28, 4)
    LOGIN = (26, 8)
    CREATE_ACCOUNT = (26, 7)
    REQUEST_CAPTCHA = (26, 20)
```

| Name | Code | Meaning |
|---|---|---|
| `HANDSHAKE` | 28,1 | First packet of a connection (client version). Answered with `Outgoing.HANDSHAKE_OK`. |
| `LANGUAGE` | 176,1 | Client picks its language. |
| `LANGUAGE_LIST` | 176,2 | Client asks for the language list. |
| `CLIENT_ERROR` | 28,4 | Client reports an internal error (logged, capped). |
| `LOGIN` | 26,8 | Login form (name, password hash, ...). |
| `CREATE_ACCOUNT` | 26,7 | Sign-up form. |
| `REQUEST_CAPTCHA` | 26,20 | Ask for a new captcha image for sign-up. |

All handled in `server/accounts/login.py`.

### Lines 10–23 — `Incoming`: in-round actions and rooms

```python
    MOVEMENT = (149, 26)
    DIED = (4, 5)
    PING_ECHO = (28, 6)
    DEFILANTE_BONUS = (5, 25)
    GOT_CHEESE = (5, 19)
    ENTERED_HOLE = (5, 18)
    SHAMAN_SUMMON = (5, 20)
    CHAT = (6, 6)
    COMMAND = (6, 26)
    COMPLETE_COMMAND = (28, 48)
    JOIN_ROOM = (5, 38)
    ROOM_LIST = (26, 35)
    EMOTE = (8, 1)
    CROUCH = (4, 9)
```

| Name | Code | Meaning |
|---|---|---|
| `MOVEMENT` | 149,26 | Mouse position/speed update (very frequent). |
| `DIED` | 4,5 | The mouse died (fell, etc.). |
| `PING_ECHO` | 28,6 | Reply to a server ping (`/ping`, see `server/commands/player.py`). |
| `DEFILANTE_BONUS` | 5,25 | Picked a bonus in *Défilante* mode (a side-scrolling mode). |
| `GOT_CHEESE` / `ENTERED_HOLE` | 5,19 / 5,18 | The two steps to win a round. |
| `SHAMAN_SUMMON` | 5,20 | Shaman places an object. |
| `CHAT` | 6,6 | Room chat message. |
| `COMMAND` | 6,26 | A `/command` typed in chat (handled in `server/commands/registry.py`). |
| `COMPLETE_COMMAND` | 28,48 | Tab-completion request for a command. |
| `JOIN_ROOM` / `ROOM_LIST` | 5,38 / 26,35 | Change room / open the room list. |
| `EMOTE` / `CROUCH` | 8,1 / 4,9 | Animations. |

### Lines 25–26 — `Incoming`: skills

```python
    UPGRADE_SKILL = (8, 21)
    RESET_SKILLS = (8, 22)
```

- Shaman skill tree: spend a point / reset all points (`server/progression/handlers.py`).

### Lines 28–45 — `Incoming`: shop and fashion

```python
    OPEN_SHOP = (20, 15)
    BUY_CLOTHING = (20, 19)
    EQUIP_CLOTHING = (20, 18)
    SET_CLOTHING_COLORS = (20, 21)
    UNLOCK_CLOTHING_COLORS = (20, 20)
    BUY_SHAMAN_ITEM = (20, 23)
    EQUIP_SHAMAN_ITEM = (20, 24)
    SET_SHAMAN_ITEM_COLORS = (20, 26)
    BUY_BANNER = (149, 33)
    BUY_OUTFIT = (20, 27)
    OUTFIT_DETAILS = (100, 31)
    FASHION_OUTFITS = (149, 12)
    ADD_FASHION_OUTFIT = (149, 13)
    REMOVE_FASHION_OUTFIT = (149, 14)
    FASHION_SALES = (149, 16)
    REMOVE_FASHION_SALE = (149, 17)
    ADD_FASHION_SALE = (149, 18)
    EQUIP_BANNER = (149, 32)
```

- `OPEN_SHOP` … `SET_SHAMAN_ITEM_COLORS`: open the shop, buy/equip clothing, set and unlock colours, buy/equip shaman items (category 20).
- `BUY_BANNER` / `EQUIP_BANNER` (149,33 / 149,32): profile banners.
- `BUY_OUTFIT` / `OUTFIT_DETAILS`: buy a full outfit from the shop's outfits tab.
- `FASHION_*` (149,12–18): the Fashion Squad staff tools to add/remove showcased outfits and sales (`server/fashion/handlers.py`).

### Lines 47–49 — `Incoming`: Tribulle and tribe house

```python
    TRIBULLE = (60, 3)
    ENTER_TRIBE_HOUSE = (16, 1)
    JOIN_TRIBE_HOUSE_INVITE = (16, 2)
```

- `TRIBULLE` (60,3): the envelope for every social request; the real request type is the first short of the payload (`Tribulle` class below). Routed in `server/social/handlers.py`.
- `ENTER_TRIBE_HOUSE` / `JOIN_TRIBE_HOUSE_INVITE`: go to your tribe's house / accept an invitation to someone else's (`server/tribes/house.py`).

### Lines 51–52 — `Incoming`: FunCorp effects

```python
    MEEP = (8, 39)
    TRANSFORM = (27, 11)
```

- `MEEP` (an explosion push) and `TRANSFORM` (change shape) are powers that FunCorp staff can grant (`server/funcorp/handlers.py`).

### Lines 54–62 — `Incoming`: inventory, trading, misc

```python
    OPEN_INVENTORY = (31, 1)
    USE_CONSUMABLE = (31, 3)
    EQUIP_CONSUMABLE = (31, 4)
    TRADE_REQUEST = (31, 5)
    TRADE_DECLINE = (31, 6)
    TRADE_CHANGE_ITEM = (31, 8)
    TRADE_READY = (31, 9)
    PAINT = (100, 40)
    SEND_LETTER = (28, 15)
```

- Category 31 is the consumables bag: open it, use an item, put it on the quick bar, and the five trade steps (request, decline, change an item, ready).
- `PAINT` (100,40): paint with a consumable. `SEND_LETTER` (28,15): send a letter item to a player.

### Line 64 — `Incoming.UNLOGGED`

```python
    UNLOGGED = frozenset({(26, 26), MOVEMENT, (8, 30), (26, 13), (100, 2), LOGIN, CREATE_ACCOUNT})
```

- A set of codes that are **never written to the debug packet log**. Despite the name, it does *not* control what a player may send before logging in. `server/game/player.py` (`Player.handle`) only logs a packet when `--debug-packets` is on, the player is logged in, *and* the code is not in this set.
- Why these: `LOGIN` and `CREATE_ACCOUNT` contain password hashes and e-mails; `MOVEMENT` is sent many times per second and would flood the log. `(26, 26)`, `(8, 30)`, `(26, 13)` and `(100, 2)` have no name in this file and no handler; from the context they are frequent or noisy client packets, but this is not documented anywhere in the repo.
- It is a `frozenset`, not a tuple, so `tests/test_login_rules.py` (which collects every tuple attribute of `Incoming`) does not require handlers for it.

### Lines 67–68 — `Outgoing.LEGACY`

```python
class Outgoing:
    LEGACY = (1, 1)
```

- Packet code that carries an old-protocol text message. Built by `legacy_packet` in `server/net/protocol.py`.

### Lines 70–76 — `Outgoing`: connection and login

```python
    HANDSHAKE_OK = (26, 3)
    PING = (28, 6)
    LANGUAGE_OK = (176, 5)
    LANGUAGE_LIST = (176, 6)
    LOGIN_OK = (26, 2)
    LOGIN_RESULT = (26, 12)
    CAPTCHA = (26, 20)
```

- `HANDSHAKE_OK`, `PING`, language replies, `LOGIN_OK` (login accepted, with player id/name/roles), `LOGIN_RESULT` (login refused with a `LoginResult` number), `CAPTCHA` (the image).

### Lines 78–86 — `Outgoing`: rooms and round start

```python
    JOINED_ROOM = (5, 21)
    NEW_MAP = (5, 2)
    ROOM_LIST = (26, 35)
    ROUND_COUNTER = (5, 1)
    PLAYER_LIST = (144, 1)
    PLAYER_JOINED = (144, 2)
    SHAMAN_INFO = (8, 11)
    ROUND_TIME = (5, 22)
    START_ROUND = (5, 10)
```

- The sequence a player sees when entering a room: `JOINED_ROOM`, `NEW_MAP` (map code + optional compressed XML), `PLAYER_LIST`, `SHAMAN_INFO`, `ROUND_TIME`, `START_ROUND`. `ROUND_COUNTER` and `PLAYER_JOINED` are sent along the way; `ROOM_LIST` answers the room list window.

### Lines 88–108 — `Outgoing`: in-round events and chat

```python
    PLAYER_MOVEMENT = (144, 48)
    PLAYER_GOT_CHEESE = (144, 6)
    PLAYER_FINISHED = (8, 6)
    PLAYER_SCORE = (8, 7)
    SHAMAN_SUMMON = (5, 20)
    CHAT_MESSAGE = (6, 6)
    MESSAGE = (6, 9)
    TRANSLATED_MESSAGE = (6, 20)
    INFO_WINDOW = (28, 46)
    COMPLETED_COMMAND = (28, 48)
    SERVER_SHUTDOWN = (28, 88)
    CURRENCY_RECEIVED = (8, 50)
    PLAYER_SIZE = (5, 31)
    LINK_MICE = (5, 48)
    NAME_COLOR = (29, 4)
    MEEP = (8, 39)
    MEEP_EXPLOSION = (8, 38)
    TRANSFORMATIONS = (27, 10)
    TRANSFORM = (27, 11)
    PLAYER_EMOTE = (8, 1)
    PLAYER_CROUCH = (4, 9)
```

| Name | Meaning |
|---|---|
| `PLAYER_MOVEMENT`, `PLAYER_GOT_CHEESE`, `PLAYER_FINISHED`, `PLAYER_SCORE`, `SHAMAN_SUMMON` | Broadcast what one player did to the room. |
| `CHAT_MESSAGE` (6,6) | A player's chat line. |
| `MESSAGE` (6,9) | A server text line in chat (HTML-like colour tags such as `<R>`, `<J>`, `<BL>`). Used by `send_message` in `server/game/messages.py`. |
| `TRANSLATED_MESSAGE` (6,20) | A message the client translates from a key. |
| `INFO_WINDOW` (28,46) | A pop-up HTML window (used by `/casier`). |
| `COMPLETED_COMMAND` (28,48) | Answer to tab-completion. |
| `SERVER_SHUTDOWN` (28,88) | "Server restarts in N ms" banner (used by `/shutdown`). |
| `CURRENCY_RECEIVED` (8,50) | "You received N cheese/fraises" notice. |
| `PLAYER_SIZE`, `LINK_MICE`, `NAME_COLOR`, `MEEP`, `MEEP_EXPLOSION`, `TRANSFORMATIONS`, `TRANSFORM` | FunCorp effects. |
| `PLAYER_EMOTE`, `PLAYER_CROUCH` | Animations echoed to the room. |

### Lines 110–134 — `Outgoing`: profile, progression, inventory, trade

```python
    PROFILE = (8, 16)
    CURRENCY_GAIN = (8, 2)
    LEVEL = (8, 8)
    XP_GAIN = (8, 9)
    SKILLS = (8, 22)
    TITLE_CHANGED = (100, 72)
    BADGE_UNLOCKED = (8, 42)
    SHOWCASE_ITEM = (8, 44)
    INVENTORY = (31, 1)
    CONSUMABLE_COUNT = (31, 2)
    CONSUMABLE_USED = (31, 3)
    TRADE_INVITE = (31, 5)
    TRADE_CANCELLED = (31, 6)
    TRADE_STARTED = (31, 7)
    TRADE_ITEM = (31, 8)
    TRADE_READY = (31, 9)
    TRADE_DONE = (31, 10)
    PAINT = (100, 40)
    ITEM_RECEIVED = (100, 67)
    PET = (100, 70)
    BADGE_BALLOON = (100, 71)
    WALLPAPER = (144, 47)
    LETTER = (28, 15)
    UNLOCKED_EMOJIS = (144, 44)
    PRELOAD_FURS = (144, 34)
```

- Profile and progression: `PROFILE`, `CURRENCY_GAIN`, `LEVEL`, `XP_GAIN`, `SKILLS`, `TITLE_CHANGED`, `BADGE_UNLOCKED`, `SHOWCASE_ITEM` (the item pops above the mouse, used when a gift code is redeemed).
- Consumables and trades: `INVENTORY`, `CONSUMABLE_COUNT`, `CONSUMABLE_USED`, `TRADE_*` (invite, cancelled, started, item changed, ready, done), `PAINT`.
- Misc: `ITEM_RECEIVED`, `PET`, `BADGE_BALLOON`, `WALLPAPER`, `LETTER`, `UNLOCKED_EMOJIS`, `PRELOAD_FURS` (furs = mouse skins).

### Lines 136–145 — `Outgoing`: shop

```python
    SHOP_DATA = (8, 20)
    SHOP_ITEM_OWNED = (20, 2)
    SHOP_PROMOTION = (20, 3)
    OUTFIT_DETAILS = (100, 31)
    FASHION_OUTFITS = (144, 22)
    FASHION_SALES = (144, 29)
    SERVER_TIME = (28, 2)
    SHOP_CURRENCY = (20, 15)
    SHOP_LOOK = (20, 17)
    SHOP_EQUIPPED_SHAMAN_ITEMS = (20, 24)
```

- `SHOP_DATA` (full catalogue and owned items), `SHOP_ITEM_OWNED`, `SHOP_PROMOTION`, `OUTFIT_DETAILS`, `FASHION_OUTFITS`, `FASHION_SALES`, `SERVER_TIME` (for sale countdowns), `SHOP_CURRENCY`, `SHOP_LOOK` (current outfit), `SHOP_EQUIPPED_SHAMAN_ITEMS`.

### Lines 147–152 — `Outgoing`: legacy codes for players and bans

```python
    LEGACY_PLAYER_DIED = (8, 5)
    LEGACY_PLAYER_LEFT = (8, 7)
    LEGACY_TITLE_UNLOCKED = (8, 14)
    LEGACY_SYNC = (8, 21)
    LEGACY_BANNED = (26, 17)
    LEGACY_BANNED_AT_LOGIN = (26, 18)
```

- These are legacy (text protocol) codes, always sent through `legacy_packet`. `LEGACY_PLAYER_DIED`, `LEGACY_PLAYER_LEFT`, `LEGACY_TITLE_UNLOCKED`, `LEGACY_SYNC` (who is the room's *sync* player, see `server/commands/room.py`), `LEGACY_BANNED` (temporary ban with duration in ms), `LEGACY_BANNED_AT_LOGIN` (permanent ban / ban shown at login). The last two are used by `server/commands/moderation.py`.

### Lines 154–155 — `Outgoing`: room extras

```python
    ROOM_PASSWORD = (5, 39)
    SNOW = (5, 23)
```

- `ROOM_PASSWORD` (the room asks for a password) and `SNOW` (start/stop snow, used by `/neige`).

### Lines 157–161 — `Outgoing`: Tribulle and tribe house

```python
    TRIBULLE = (60, 3)
    TRIBULLE_VERSION = (60, 4)
    TRIBE_HOUSE_INVITE = (16, 2)
    LEGACY_TRIBE_HOUSE_MAP_ERROR = (16, 4)
    LEGACY_MUSIC = (26, 12)
```

- `TRIBULLE` (60,3): envelope for social answers and events. `TRIBULLE_VERSION` (60,4): sent at handshake to say Tribulle 2 is on.
- `TRIBE_HOUSE_INVITE` (16,2) is a normal packet; `LEGACY_TRIBE_HOUSE_MAP_ERROR` (16,4) and `LEGACY_MUSIC` (26,12) are legacy codes (`/music` in `server/tribes/house.py`).

### Lines 164–201 — `Tribulle`: request codes (client → server)

```python
class Tribulle:
    CHANGE_GENDER = 10
    CHANGE_AVATAR = 13
    ADD_FRIEND = 18
    REMOVE_FRIEND = 20
    PROPOSE_MARRIAGE = 22
    ANSWER_MARRIAGE = 24
    REQUEST_DIVORCE = 26
    OPEN_FRIEND_LIST = 28
    CLOSE_FRIEND_LIST = 30
    ADD_IGNORE = 42
    REMOVE_IGNORE = 44
    REQUEST_IGNORE_LIST = 46
    SEND_CHANNEL_MESSAGE = 48
    SEND_TRIBE_MESSAGE = 50
    SEND_WHISPER = 52
    JOIN_CHANNEL = 54
    LEAVE_CHANNEL = 56
    CHANNEL_MEMBERS = 58
    SET_SILENCE = 60
    INVITE_TO_TRIBE = 78
    ANSWER_TRIBE_INVITE = 80
    LEAVE_TRIBE = 82
    CREATE_TRIBE = 84
    CHANGE_TRIBE_GREETING = 98
    CHANGE_TRIBE_HOUSE_MAP = 102
    KICK_TRIBE_MEMBER = 104
    OPEN_TRIBE = 108
    CLOSE_TRIBE = 110
    ASSIGN_TRIBE_RANK = 112
    CHANGE_RANK_PERMISSION = 114
    RENAME_TRIBE_RANK = 116
    ADD_TRIBE_RANK = 118
    DELETE_TRIBE_RANK = 120
    SWAP_TRIBE_RANKS = 122
    DESIGNATE_TRIBE_CHIEF = 126
    DISSOLVE_TRIBE = 128
    TRIBE_HISTORY = 132
```

- These are sub-codes read from the first short of an `Incoming.TRIBULLE` packet (`on_tribulle` in `server/social/handlers.py`: `code = packet.short()`).
- Requests always have **even** numbers. Grouped: gender/avatar (10, 13), friends and marriage (18–30), blacklist "ignore" (42–46), chat channels, tribe chat and whispers (48–60), tribe management (78–132).

### Lines 203–269 — `Tribulle`: answers and events (server → client)

```python
    CONNECTION_INFO = 3
    CHANGE_GENDER_RESULT = 11
    GENDER_CHANGED = 12
    CHANGE_AVATAR_RESULT = 14
    AVATAR_CHANGED = 15
    ADD_FRIEND_RESULT = 19
    REMOVE_FRIEND_RESULT = 21
    PROPOSE_MARRIAGE_RESULT = 23
    ANSWER_MARRIAGE_RESULT = 25
    DIVORCE_RESULT = 27
    OPEN_FRIEND_LIST_RESULT = 29
    CLOSE_FRIEND_LIST_RESULT = 31
    FRIEND_CONNECTED = 32
    FRIEND_DISCONNECTED = 33
    FRIEND_LIST = 34
    FRIEND_UPDATED = 35
    FRIEND_ADDED = 36
    FRIEND_REMOVED = 37
    MARRIAGE_PROPOSED = 38
    MARRIED = 39
    MARRIAGE_REFUSED = 40
    DIVORCED = 41
    ADD_IGNORE_RESULT = 43
    REMOVE_IGNORE_RESULT = 45
    IGNORE_LIST = 47
    CHANNEL_MESSAGE_RESULT = 49
    TRIBE_MESSAGE_RESULT = 51
    WHISPER_RESULT = 53
    JOIN_CHANNEL_RESULT = 55
    LEAVE_CHANNEL_RESULT = 57
    CHANNEL_MEMBERS_RESULT = 59
    SILENCE_RESULT = 61
    CHANNEL_JOINED = 62
    CHANNEL_LEFT = 63
    CHANNEL_MESSAGE = 64
    TRIBE_MESSAGE = 65
    WHISPER = 66
    INVITE_TO_TRIBE_RESULT = 79
    ANSWER_TRIBE_INVITE_RESULT = 81
    LEAVE_TRIBE_RESULT = 83
    CREATE_TRIBE_RESULT = 85
    TRIBE_INVITATION = 86
    TRIBE_INVITE_ANSWERED = 87
    TRIBE_MEMBER_CONNECTED = 88
    TRIBE_INFO = 89
    TRIBE_MEMBER_DISCONNECTED = 90
    TRIBE_MEMBER_JOINED = 91
    TRIBE_MEMBER_LEFT = 92
    TRIBE_MEMBER_KICKED = 93
    CHANGE_TRIBE_GREETING_RESULT = 99
    CHANGE_TRIBE_HOUSE_MAP_RESULT = 103
    KICK_TRIBE_MEMBER_RESULT = 105
    OPEN_TRIBE_RESULT = 109
    CLOSE_TRIBE_RESULT = 111
    ASSIGN_TRIBE_RANK_RESULT = 113
    CHANGE_RANK_PERMISSION_RESULT = 115
    RENAME_TRIBE_RANK_RESULT = 117
    ADD_TRIBE_RANK_RESULT = 119
    DELETE_TRIBE_RANK_RESULT = 121
    SWAP_TRIBE_RANKS_RESULT = 123
    TRIBE_RANK_CHANGED = 124
    TRIBE_GREETING_CHANGED = 125
    DESIGNATE_TRIBE_CHIEF_RESULT = 127
    DISSOLVE_TRIBE_RESULT = 129
    TRIBE = 130
    TRIBE_MEMBER_UPDATED = 131
    TRIBE_HISTORY_RESULT = 133
```

- Naming pattern: a request `X = n` usually has an answer `X_RESULT = n + 1` (e.g. `ADD_FRIEND = 18` → `ADD_FRIEND_RESULT = 19`). A result packet carries the request's sequence number and an outcome byte (see `result()` in `server/social/tribulle.py`).
- The other names are **events** pushed without a request: `FRIEND_CONNECTED` (32), `WHISPER` (66), `TRIBE_MEMBER_JOINED` (91), `TRIBE` (130, the full tribe info), etc.
- `CONNECTION_INFO = 3` is sent when the social session starts.

### Lines 271–289 — `Tribulle`: outcome values

```python
    SUCCESS = 1
    IMPOSSIBLE = 4
    PROPOSAL_PENDING = 6
    LIMIT_REACHED = 7
    INVALID_NAME = 8
    NAME_TAKEN = 9
    NOT_CONNECTED = 11
    UNKNOWN_PLAYER = 12
    NOT_ENOUGH_CHEESE = 14
    ALREADY_MARRIED = 15
    NO_RIGHTS = 16
    NOT_IN_TRIBE = 17
    ALREADY_IN_TRIBE = 18
    RANK_UNCHANGED = 19
    SEVERAL_CHIEFS = 20
    TOO_LONG = 22
    MUTED = 23
    SILENCED = 25
    BLACKLISTED = 27
```

- The outcome byte of a `*_RESULT` packet. `SUCCESS = 1`; the others tell the client which error text to show (unknown player, not enough cheese, no rights, muted, blacklisted, ...).
- They share the `Tribulle` class with the codes above, so `Tribulle.SUCCESS` and `Tribulle.CONNECTION_INFO` live side by side even though they are used in different fields. Some numbers collide on purpose (e.g. `NOT_CONNECTED = 11` and `CHANGE_GENDER_RESULT = 11`); context decides.

### Lines 292–299 — `LoginResult`

```python
class LoginResult:
    ALREADY_CONNECTED = 1
    WRONG_LOGIN = 2
    NAME_TAKEN = 3
    BAD_NAME = 4
    SIGNED_UP_RECENTLY = 5
    WRONG_CAPTCHA = 7
    EMAIL_TAKEN = 10
```

- The number sent in `Outgoing.LOGIN_RESULT` to show a login/sign-up error: already connected, wrong login, name taken, bad name, signed up too recently, wrong captcha, e-mail taken.
- The server shows only `WRONG_LOGIN` for locked accounts and blocked IPs too, so an attacker cannot tell why a login failed (see `server/accounts/login.py`).

## How it behaves at runtime

The file does nothing by itself. Example of how its names are used when a player adds a friend:

1. The client sends packet `(60, 3)` with payload `short 18, int sequence, utf "Name#0000"`.
2. `Player.handle` looks up `ROUTES[(60, 3)]`, registered with `@handles(Incoming.TRIBULLE)` in `server/social/handlers.py`.
3. `on_tribulle` reads the short `18` = `Tribulle.ADD_FRIEND` and calls the friends request handler.
4. The handler answers with `Packet(Outgoing.TRIBULLE).short(Tribulle.ADD_FRIEND_RESULT).int(sequence).byte(Tribulle.SUCCESS)` and pushes `Tribulle.FRIEND_ADDED` to the player.

## Gotchas

- **Codes are not unique across classes or directions.** The same tuple appears in `Incoming` and `Outgoing` (e.g. `(6, 6)` chat, `(31, 1)` inventory), and legacy codes reuse digits of real packet codes.
- **`LEGACY_*` codes must go through `legacy_packet`.** Passing one to `Packet(...)` would send a real packet with that code, which the client would misread.
- **Every tuple in `Incoming` needs a handler**, or `tests/test_login_rules.py::test_every_incoming_code_is_routed` fails. Add the constant and the `@handles` handler together.
- **`UNLOGGED` is about logging, not permissions.** Do not rely on it to block packets before login.
- **No duplicate check.** Two constants with the same value in one class are allowed silently; `@handles` would catch a duplicate handler, not a duplicate name.
- Values come from the client's decompiled code; changing one breaks compatibility with the real client.
