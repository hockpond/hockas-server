# server/social/friends.py

**What this file does.** It implements the "contacts" half of the Tribulle social protocol: changing your gender and avatar, the friend list (with online status and current room), adding and removing friends, marriage (proposal, answer, divorce) and the blacklist ("ignore list"). Lists live in two SQLite tables (`friends` and `ignores`) owned by `server/accounts/store.py`; pending marriage proposals live in memory in `World.proposals`. At the bottom, a `REQUESTS` table maps each incoming Tribulle code to the function that handles it; `server/social/handlers.py` merges that table into the single Tribulle router.

## Where it fits

| Direction | File | What it uses |
|---|---|---|
| imported by | `server/social/handlers.py` | `REQUESTS`, `friend_list`, `ignored_names`, `tell_friends` (login, room change, logout) |
| imported by | `server/social/chat.py` | `FRIENDS`, `IGNORES` table names (whisper checks) |
| imported by | `tests/test_social.py` | `FRIENDS`, `IGNORES` (to seed / inspect the tables) |
| depends on | `server/social/tribulle.py` | `tribulle`, `result`, `names`, `location`, `is_registered`, `OFFLINE`, `TRANSFORMICE` |
| depends on | `server/accounts/store.py` (via `world.accounts`) | `ContactInfo`, `contacts`, `has_contact`, `add_contact`, `remove_contact`, `followers`, `contact_info`, `soulmate`, `marry`, `divorce`, `set_gender` |
| depends on | `server/accounts/nicknames.py` | `name_key` (case-insensitive, tag-less comparison key) |
| depends on | `server/net/opcodes.py`, `server/net/protocol.py` | `Tribulle` codes, `Packet` |
| type hints only | `server/game/player.py`, `server/game/world.py` | `Player`, `World` |

```mermaid
flowchart LR
    client((client)) -->|"(60,3) code 18, 20, 22..."| handlers[social/handlers.py]
    handlers -->|REQUESTS| F[social/friends.py]
    F --> T[social/tribulle.py]
    F --> store[(accounts/store.py<br/>friends, ignores, accounts.soulmate)]
    F --> world[game/world.py<br/>find_player, proposals]
    chat[social/chat.py] -->|FRIENDS, IGNORES| F
```

## Key ideas

| Term | Meaning |
|---|---|
| Tribulle | The social sub-protocol, carried inside packet `(60, 3)`; the first 2 body bytes are the Tribulle code (see `social/tribulle.py.md`). |
| Sequence / outcome | Each client request has a 4-byte sequence number; the server answers with a "…_RESULT" packet repeating it plus a 1-byte outcome (`SUCCESS`, `IMPOSSIBLE`, ...). |
| Contact table | `friends` and `ignores` are SQLite tables with rows `(owner, name)`: "owner has name in their list". The relation is one-way; A can list B without B listing A. |
| Mutual friend | In this file, "mutual" means the friend also lists the owner back, **or** the friend is the owner's soulmate. Only mutual friends see each other's online status and room. |
| Follower | Someone who has you in *their* friend list (`accounts.followers(name)`). |
| Soulmate | The player you are married to. Stored in the `accounts.soulmate` column and cached on `Player.soulmate` at login. The client shows the soulmate in a special first slot of the friend list. |
| `ContactInfo` | A small dataclass from `accounts/store.py`: `id` (account row id), `name` (tagged, e.g. `Bob#0042`), `gender`, `last_seen` (Unix seconds). |
| Name tag / `name_key` | Names are shown as `Name#1234`. `name_key()` strips the tag and lower-cases it, so `bob`, `Bob#0042` and `BOB` compare equal. |
| `tribulle_online` | A `Player` flag set by `handlers.on_login` once the player is "online" on the social network (registered players only); cleared at logout. |
| Lambda | An anonymous one-expression function. The `REQUESTS` dict uses lambdas to read the request fields in wire order and call the real function. |

## Walkthrough

### Line 1 — module docstring

```python
"""Tribulle 2 (60,3) contacts: gender, avatar, friend list, marriage and blacklist."""
```

- Lists what the file covers: gender, avatar, friend list, marriage, blacklist.

### Line 3 — postponed annotations

```python
from __future__ import annotations
```

- Type hints are stored as strings, so `Player` and `World` can appear in hints without being imported at runtime.

### Lines 5–11 — imports

```python
from typing import TYPE_CHECKING, List, Optional

from server.accounts.nicknames import name_key
from server.accounts.store import ContactInfo
from server.net.opcodes import Tribulle
from server.net.protocol import Packet
from server.social.tribulle import OFFLINE, TRANSFORMICE, is_registered, location, names, result, tribulle
```

- `TYPE_CHECKING`, `List`, `Optional` are typing helpers.
- `name_key` normalises names for comparisons (no tag, lower case).
- `ContactInfo` is the record returned by `accounts.contact_info()`; it is imported for real (not only for type checking) but is only used in annotations here.
- `Tribulle` holds the codes and outcomes; `Packet` is the packet builder.
- From `social/tribulle.py`: the `OFFLINE`/`TRANSFORMICE` status values and the shared helpers.

### Lines 13–15 — type-only imports

```python
if TYPE_CHECKING:
    from server.game.player import Player
    from server.game.world import World
```

- `Player` and `World` are needed for hints only; importing them at runtime would create an import cycle (`game/player.py` imports `social/handlers.py`, which imports this file).

### Lines 17–19 — constants

```python
GENDERS = (0, 1, 2)
FRIENDS, IGNORES = 'friends', 'ignores'
MAX_CONTACTS = 500
```

- `GENDERS = (0, 1, 2)`: the only gender values accepted from the client. In `game/messages.py`, `gender == 1` selects feminine translations; the exact meaning of 0 and 2 is the client's (not defined in this repo).
- `FRIENDS, IGNORES`: the SQLite table names, passed as the `table`/`kind` argument to the accounts store. The store builds SQL with them using f-strings, so they must stay fixed constants, never user input.
- `MAX_CONTACTS = 500`: the most friends (or blacklisted names) one account can have.

### Lines 22–36 — one friend row (TribulleFriend)

```python
def friend_record(packet: Packet, world: World, owner: str, info: Optional[ContactInfo]) -> Packet:
    """One TribulleFriend; online state and room are only shown to friends who were added back."""
    if not info:
        return packet.int(0).utf('').byte(0).int(0).byte(0).byte(0).int(OFFLINE).utf('').int(0)
    mutual = world.accounts.has_contact(FRIENDS, info.name, owner) or name_key(
        world.accounts.soulmate(owner) or ''
    ) == name_key(info.name)
    friend = world.find_player(info.name) if mutual else None
    online = friend if friend and friend.tribulle_online else None
    packet.int(info.id).utf(info.name).byte(online.gender if online else info.gender).int(0).byte(mutual)
    if online:
        packet.byte(1).int(TRANSFORMICE).utf(location(online))
    else:
        packet.byte(0).int(OFFLINE).utf('')
    return packet.int(info.last_seen // 60)
```

- Writes one friend record into `packet`. The client reads, in order: `id` (int), `name` (utf), `gender` (byte), `avatar` (int), `mutual` (byte), `online` (byte), `service` (int), `location` (utf), `last_seen` (int, minutes). The test helper `read_friend` in `tests/test_social.py` reads exactly these fields.
- Line 24–25: no info (for example "no soulmate") writes an empty record with id 0, empty name, `OFFLINE` and no location. The friend list always starts with a soulmate slot, so this blank is how "not married" is sent.
- Lines 26–28: `mutual` is `True` when the friend lists `owner` back, or when the friend is `owner`'s soulmate. `soulmate(owner) or ''` avoids calling `name_key(None)`.
- Line 29: the live `Player` object is only looked up for mutual friends; one-way friends are never shown as online.
- Line 30: a player who is connected but not yet `tribulle_online` (or a guest) counts as offline.
- Line 31: account id, tagged name, the live gender if online (it may have just changed) or the stored one, avatar `0` (avatars are not stored, see `change_avatar`), then `mutual` as a byte (`True` becomes `1`).
- Lines 32–35: online friends get `online=1`, service `TRANSFORMICE` (4) and their room name; others get `0`, `OFFLINE` (1), empty room.
- Line 36: `last_seen` is converted from seconds to minutes, the unit the client expects.

### Lines 39–43 — friends of a player

```python
def friends_of(player: Player) -> List[ContactInfo]:
    if not is_registered(player):
        return []
    accounts = player.world.accounts
    return [accounts.contact_info(name) for name in accounts.contacts(FRIENDS, player.name)]
```

- Guests have no friends (empty list, no database access).
- Otherwise, reads the owner's friend names from the `friends` table and turns each into a `ContactInfo`. That is one extra query per friend (up to 500).
- `contacts()` joins with `accounts`, so friends whose account no longer exists are dropped there. `contact_info()` could still return `None` in a race; `friend_record` handles `None` as a blank row.

### Lines 46–47 — soulmate record

```python
def soulmate_info(player: Player) -> Optional[ContactInfo]:
    return player.world.accounts.contact_info(player.soulmate) if player.soulmate else None
```

- The `ContactInfo` of the player's spouse, or `None` when `player.soulmate` is empty.

### Lines 50–56 — whole friend list

```python
def friend_list(packet: Packet, player: Player) -> Packet:
    friend_record(packet, player.world, player.name, soulmate_info(player))
    friends = friends_of(player)
    packet.short(len(friends))
    for info in friends:
        friend_record(packet, player.world, player.name, info)
    return packet
```

- Writes the soulmate slot first (always present, blank if unmarried), then a 2-byte count, then one row per friend.
- Rows are written from the point of view of `player` (`owner = player.name`), which decides `mutual`.
- The soulmate may also appear a second time in the normal list if the player added them as a friend.
- Used by the connection info at login (`handlers.on_login`), by `open_friend_list`, and after a wedding.

### Lines 59–60 — blacklisted names

```python
def ignored_names(player: Player) -> List[str]:
    return player.world.accounts.contacts(IGNORES, player.name) if is_registered(player) else []
```

- The names in the player's `ignores` table, or `[]` for guests. Sent at login and by `send_ignore_list`.

### Lines 63–70 — mutual friends who are online

```python
def mutual_online_friends(player: Player) -> List[Player]:
    world = player.world
    friends = {name_key(name) for name in world.accounts.contacts(FRIENDS, player.name)}
    online = [world.find_player(name) for name in world.accounts.followers(player.name) if name_key(name) in friends]
    mate = world.find_player(player.soulmate) if player.soulmate else None
    if mate and mate not in online:
        online.append(mate)
    return [friend for friend in online if friend]
```

- `friends`: keys of everybody the player lists.
- `online`: the people who list the player back (`followers`) **and** are in the player's list, resolved to live `Player` objects (`find_player` returns `None` for anyone offline).
- Lines 67–69: the soulmate counts as a mutual friend even if neither lists the other; added once.
- Line 70: drops the `None` entries left by offline followers.
- `find_player` only sees players who are inside a room; a player still logging in is not found.

### Lines 73–79 — notify mutual friends

```python
def tell_friends(player: Player, notice: Optional[int] = None) -> None:
    """Sends the player's updated friend row (and an optional connect/disconnect notice) to mutual friends."""
    info = player.world.accounts.contact_info(player.name)
    for friend in mutual_online_friends(player):
        if notice is not None:
            friend.send(tribulle(notice).utf(player.name))
        friend.send(friend_record(tribulle(Tribulle.FRIEND_UPDATED), player.world, friend.name, info))
```

- The docstring says it: send our updated row, plus an optional connect/disconnect notice, to every mutual online friend.
- Line 75: our own `ContactInfo` (fresh from the database, so it has the current gender and last-seen time).
- Lines 77–78: when `notice` is given (`FRIEND_CONNECTED` = 32 or `FRIEND_DISCONNECTED` = 33), the friend first gets a short packet with our name, which the client turns into a chat notice.
- Line 79: then a `FRIEND_UPDATED` (35) row, built from the friend's point of view (`owner = friend.name`), so their client refreshes our line (online state, room, gender).
- Called with no notice on room changes and gender changes; with a notice on login/logout (see `handlers.py`).

### Lines 82–91 — change gender (request 10)

```python
def change_gender(player: Player, sequence: int, gender: int) -> None:
    if gender not in GENDERS:
        return result(player, Tribulle.CHANGE_GENDER_RESULT, sequence, Tribulle.IMPOSSIBLE)
    player.gender = gender
    if is_registered(player):
        player.world.accounts.set_gender(player.name, gender)
    result(player, Tribulle.CHANGE_GENDER_RESULT, sequence)
    player.send(tribulle(Tribulle.GENDER_CHANGED).byte(gender))
    if player.tribulle_online:
        tell_friends(player)
```

- Rejects anything outside `GENDERS` with `IMPOSSIBLE`.
- Updates the live player, and the database only for registered players (guests keep it for the session).
- Answers `CHANGE_GENDER_RESULT` (11), then sends `GENDER_CHANGED` (12) with the new value so the client updates its UI.
- If the player is on the social network, mutual friends get the updated row.

### Lines 94–96 — change avatar (request 13)

```python
def change_avatar(player: Player, sequence: int, avatar: int) -> None:
    result(player, Tribulle.CHANGE_AVATAR_RESULT, sequence)
    player.send(tribulle(Tribulle.AVATAR_CHANGED).int(avatar))
```

- Always succeeds and echoes `AVATAR_CHANGED` (15) with the avatar id, but nothing is stored: friend rows always send avatar `0`. It is a minimal answer so the client gets its reply; nothing else in the server uses avatars.

### Lines 99–101 — open friend list (request 28)

```python
def open_friend_list(player: Player, sequence: int) -> None:
    result(player, Tribulle.OPEN_FRIEND_LIST_RESULT, sequence)
    player.send(friend_list(tribulle(Tribulle.FRIEND_LIST), player))
```

- Answers `OPEN_FRIEND_LIST_RESULT` (29), then sends the full list as `FRIEND_LIST` (34).

### Lines 104–114 — can this contact be added?

```python
def new_contact_outcome(player: Player, kind: str, info: Optional[ContactInfo]) -> int:
    accounts = player.world.accounts
    if not info:
        return Tribulle.UNKNOWN_PLAYER
    if not is_registered(player) or name_key(info.name) == name_key(player.name):
        return Tribulle.IMPOSSIBLE
    if accounts.has_contact(kind, player.name, info.name):
        return Tribulle.IMPOSSIBLE
    if len(accounts.contacts(kind, player.name)) >= MAX_CONTACTS:
        return Tribulle.LIMIT_REACHED
    return Tribulle.SUCCESS
```

- Shared validation for adding a friend or a blacklist entry; returns the outcome code to send.
- No such account: `UNKNOWN_PLAYER`.
- Guest caller, or adding yourself (compared with `name_key`): `IMPOSSIBLE`.
- Already in that list: `IMPOSSIBLE`.
- List already holds `MAX_CONTACTS` (500): `LIMIT_REACHED`.
- Otherwise `SUCCESS`.

### Lines 117–122 — refresh our row for one friend

```python
def update_row_for_friend(player: Player, friend_name: str) -> None:
    accounts = player.world.accounts
    friend = player.world.find_player(friend_name)
    if friend and accounts.has_contact(FRIENDS, friend_name, player.name):
        me = accounts.contact_info(player.name)
        friend.send(friend_record(tribulle(Tribulle.FRIEND_UPDATED), player.world, friend.name, me))
```

- If `friend_name` is online and lists us, send them our row again. Needed after we add or remove them, because that flips the `mutual` flag on *their* view of us (they now see / stop seeing our online status).

### Lines 125–135 — add friend (request 18)

```python
def add_friend(player: Player, sequence: int, name: str) -> None:
    accounts = player.world.accounts
    info = accounts.contact_info(name)
    outcome = new_contact_outcome(player, FRIENDS, info)
    result(player, Tribulle.ADD_FRIEND_RESULT, sequence, outcome)
    if outcome != Tribulle.SUCCESS:
        return
    accounts.add_contact(FRIENDS, player.name, info.name)
    accounts.remove_contact(IGNORES, player.name, info.name)
    player.send(friend_record(tribulle(Tribulle.FRIEND_ADDED), player.world, player.name, info))
    update_row_for_friend(player, info.name)
```

- Looks the name up, validates it, and always answers `ADD_FRIEND_RESULT` (19) with the outcome.
- On success: inserts into `friends`, removes the same name from `ignores` (you can't both befriend and blacklist someone), sends `FRIEND_ADDED` (36) with the new row, and refreshes our row on the friend's side.
- `info.name` (the canonical stored, tagged name) is used for storage, not the raw text the client typed.

### Lines 138–145 — remove friend (request 20)

```python
def remove_friend(player: Player, sequence: int, name: str) -> None:
    accounts = player.world.accounts
    info = accounts.contact_info(name)
    if not info or not is_registered(player) or not accounts.remove_contact(FRIENDS, player.name, info.name):
        return result(player, Tribulle.REMOVE_FRIEND_RESULT, sequence, Tribulle.IMPOSSIBLE)
    result(player, Tribulle.REMOVE_FRIEND_RESULT, sequence)
    player.send(tribulle(Tribulle.FRIEND_REMOVED).int(info.id))
    update_row_for_friend(player, info.name)
```

- Fails with `IMPOSSIBLE` when the account is unknown, the caller is a guest, or the name was not in the list (`remove_contact` returns `False` when no row was deleted).
- Otherwise answers `REMOVE_FRIEND_RESULT` (21), sends `FRIEND_REMOVED` (37) with the account id (the client removes rows by id), and refreshes our row for them (they are no longer mutual).

### Lines 148–161 — propose marriage (request 22)

```python
def propose_marriage(player: Player, sequence: int, name: str) -> None:
    code = Tribulle.PROPOSE_MARRIAGE_RESULT
    if not is_registered(player) or player.soulmate or name_key(name) == name_key(player.name):
        return result(player, code, sequence, Tribulle.IMPOSSIBLE)
    target = player.world.find_player(name)
    if not target or not target.tribulle_online:
        return result(player, code, sequence, Tribulle.NOT_CONNECTED)
    if target.soulmate:
        return result(player, code, sequence, Tribulle.ALREADY_MARRIED)
    if name_key(player.name) in player.world.proposals:
        return result(player, code, sequence, Tribulle.PROPOSAL_PENDING)
    result(player, code, sequence)
    player.world.proposals[name_key(player.name)] = name_key(target.name)
    target.send(tribulle(Tribulle.MARRIAGE_PROPOSED).utf(player.name))
```

- Guest, already married, or proposing to yourself: `IMPOSSIBLE`.
- Target not online on the social network: `NOT_CONNECTED`.
- Target already married: `ALREADY_MARRIED`.
- The proposer already has a pending proposal (to anyone): `PROPOSAL_PENDING`. `world.proposals` maps proposer key to target key, so one proposer has at most one pending proposal; a target can receive several.
- On success: answers `SUCCESS`, stores the proposal in memory, and sends `MARRIAGE_PROPOSED` (38) with the proposer's name to the target.
- Proposals are never written to the database; `handlers.on_logout` deletes every proposal that involves a player who leaves.

### Lines 164–178 — answer marriage (request 24)

```python
def answer_marriage(player: Player, sequence: int, name: str, accepted: int) -> None:
    proposer = player.world.find_player(name)
    if not proposer or player.world.proposals.get(name_key(proposer.name)) != name_key(player.name):
        return result(player, Tribulle.ANSWER_MARRIAGE_RESULT, sequence, Tribulle.NOT_CONNECTED)
    del player.world.proposals[name_key(proposer.name)]
    if not accepted:
        result(player, Tribulle.ANSWER_MARRIAGE_RESULT, sequence)
        return proposer.send(tribulle(Tribulle.MARRIAGE_REFUSED).utf(player.name))
    if not player.world.accounts.marry(player.name, proposer.name):
        return result(player, Tribulle.ANSWER_MARRIAGE_RESULT, sequence, Tribulle.IMPOSSIBLE)
    result(player, Tribulle.ANSWER_MARRIAGE_RESULT, sequence)
    player.soulmate, proposer.soulmate = proposer.name, player.name
    for spouse, partner in ((player, proposer), (proposer, player)):
        spouse.send(friend_list(tribulle(Tribulle.FRIEND_LIST), spouse))
        spouse.send(tribulle(Tribulle.MARRIED).utf(partner.name))
```

- Line 165–167: the proposer must still be online and their pending proposal must point at the answering player; otherwise `NOT_CONNECTED`.
- Line 168: the proposal is consumed in every remaining case.
- Lines 169–171: a refusal answers `SUCCESS` to the answerer and sends `MARRIAGE_REFUSED` (40) with the answerer's name to the proposer.
- Lines 172–173: `accounts.marry` updates both rows only if both accounts exist and are still unmarried; otherwise `IMPOSSIBLE` (for example one of them got married to someone else in the meantime).
- Lines 174–175: success; both in-memory `Player.soulmate` fields are set to the partner's name.
- Lines 176–178: each spouse gets a fresh `FRIEND_LIST` (so the soulmate slot is filled) and a `MARRIED` (39) notice with the partner's name.

### Lines 181–189 — divorce side effects for one player

```python
def divorced(player: Player, partner: str, author: bool) -> None:
    player.soulmate = ''
    player.send(tribulle(Tribulle.DIVORCED).utf(partner).byte(author))
    info = player.world.accounts.contact_info(partner)
    if not info:
        return
    player.send(tribulle(Tribulle.FRIEND_REMOVED).int(info.id))
    if player.world.accounts.has_contact(FRIENDS, player.name, partner):
        player.send(friend_record(tribulle(Tribulle.FRIEND_ADDED), player.world, player.name, info))
```

- Clears the in-memory soulmate.
- Sends `DIVORCED` (41) with the ex's name and `author` (1 for the player who asked for the divorce, 0 for the other).
- If the ex's account still exists, sends `FRIEND_REMOVED` with the ex's id to drop the soulmate entry from the client list, then, if the ex is also in this player's normal friend list, `FRIEND_ADDED` to put them back as an ordinary friend.

### Lines 192–200 — divorce (request 26)

```python
def divorce(player: Player, sequence: int) -> None:
    partner = player.world.accounts.divorce(player.name) if is_registered(player) else None
    if not partner:
        return result(player, Tribulle.DIVORCE_RESULT, sequence, Tribulle.IMPOSSIBLE)
    result(player, Tribulle.DIVORCE_RESULT, sequence)
    divorced(player, partner, True)
    ex = player.world.find_player(partner)
    if ex:
        divorced(ex, player.name, False)
```

- `accounts.divorce` clears `soulmate` on both rows and returns the partner's name, or `None` when the caller is not married. Guests are never married.
- Not married: `IMPOSSIBLE`.
- Otherwise answers `DIVORCE_RESULT` (27), applies `divorced()` to the caller (`author=True`) and, if the ex is online, to the ex (`author=False`). An offline ex just finds `soulmate` empty at the next login.

### Lines 203–209 — add to blacklist (request 42)

```python
def add_ignore(player: Player, sequence: int, name: str) -> None:
    accounts = player.world.accounts
    info = accounts.contact_info(name)
    outcome = new_contact_outcome(player, IGNORES, info)
    if outcome == Tribulle.SUCCESS:
        accounts.add_contact(IGNORES, player.name, info.name)
    result(player, Tribulle.ADD_IGNORE_RESULT, sequence, outcome)
```

- Same validation as friends, against the `ignores` table.
- Inserts only on success, then answers `ADD_IGNORE_RESULT` (43) with the outcome.
- Unlike `add_friend`, it does **not** remove the person from the friend list.

### Lines 212–215 — remove from blacklist (request 44)

```python
def remove_ignore(player: Player, sequence: int, name: str) -> None:
    if is_registered(player):
        player.world.accounts.remove_contact(IGNORES, player.name, name)
    result(player, Tribulle.REMOVE_IGNORE_RESULT, sequence)
```

- Deletes the row for registered players. Always answers `SUCCESS` (45), even if the name was not blacklisted.

### Lines 218–219 — send blacklist (request 46)

```python
def send_ignore_list(player: Player, sequence: int) -> None:
    player.send(names(tribulle(Tribulle.IGNORE_LIST).int(sequence), ignored_names(player)))
```

- Sends `IGNORE_LIST` (47): the sequence number followed directly by the name list. Note there is **no outcome byte** in this reply, unlike most results.

### Lines 222–235 — request table

```python
REQUESTS = {
    Tribulle.CHANGE_GENDER: lambda player, packet: change_gender(player, packet.int(), packet.byte()),
    Tribulle.CHANGE_AVATAR: lambda player, packet: change_avatar(player, packet.int(), packet.int()),
    Tribulle.OPEN_FRIEND_LIST: lambda player, packet: open_friend_list(player, packet.int()),
    Tribulle.CLOSE_FRIEND_LIST: lambda player, packet: result(player, Tribulle.CLOSE_FRIEND_LIST_RESULT, packet.int()),
    Tribulle.ADD_FRIEND: lambda player, packet: add_friend(player, packet.int(), packet.utf()),
    Tribulle.REMOVE_FRIEND: lambda player, packet: remove_friend(player, packet.int(), packet.utf()),
    Tribulle.PROPOSE_MARRIAGE: lambda player, packet: propose_marriage(player, packet.int(), packet.utf()),
    Tribulle.ANSWER_MARRIAGE: lambda player, packet: answer_marriage(player, packet.int(), packet.utf(), packet.byte()),
    Tribulle.REQUEST_DIVORCE: lambda player, packet: divorce(player, packet.int()),
    Tribulle.ADD_IGNORE: lambda player, packet: add_ignore(player, packet.int(), packet.utf()),
    Tribulle.REMOVE_IGNORE: lambda player, packet: remove_ignore(player, packet.int(), packet.utf()),
    Tribulle.REQUEST_IGNORE_LIST: lambda player, packet: send_ignore_list(player, packet.int()),
}
```

- Maps each incoming Tribulle code to a lambda that reads the request fields in the order the client wrote them (sequence int first, then the arguments) and calls the function above.
- Python evaluates call arguments left to right, so `packet.int(), packet.utf()` reads the sequence before the name, matching the wire order.

| Code | Request | Fields after the sequence | Handler |
|---|---|---|---|
| 10 | `CHANGE_GENDER` | byte gender | `change_gender` |
| 13 | `CHANGE_AVATAR` | int avatar | `change_avatar` |
| 28 | `OPEN_FRIEND_LIST` | none | `open_friend_list` |
| 30 | `CLOSE_FRIEND_LIST` | none | answers `CLOSE_FRIEND_LIST_RESULT` (31) directly |
| 18 | `ADD_FRIEND` | utf name | `add_friend` |
| 20 | `REMOVE_FRIEND` | utf name | `remove_friend` |
| 22 | `PROPOSE_MARRIAGE` | utf name | `propose_marriage` |
| 24 | `ANSWER_MARRIAGE` | utf proposer, byte accepted | `answer_marriage` |
| 26 | `REQUEST_DIVORCE` | none | `divorce` |
| 42 | `ADD_IGNORE` | utf name | `add_ignore` |
| 44 | `REMOVE_IGNORE` | utf name | `remove_ignore` |
| 46 | `REQUEST_IGNORE_LIST` | none | `send_ignore_list` |

## How it behaves at runtime

Example: Alice adds Bob, who already has Alice in his list and is online.

```mermaid
sequenceDiagram
    participant A as Alice (client)
    participant S as server (friends.py)
    participant DB as accounts.db
    participant B as Bob (client)
    A->>S: (60,3) 18, seq 5, "Bob"
    S->>DB: contact_info("Bob"), has_contact, count
    S-->>A: 19, seq 5, SUCCESS
    S->>DB: add_contact(friends, Alice, Bob), remove_contact(ignores, Alice, Bob)
    S-->>A: 36 FRIEND_ADDED, Bob's row (mutual=1, online=1, room "en-1")
    S-->>B: 35 FRIEND_UPDATED, Alice's row (now mutual, shows her room)
```

Marriage: Alice sends 22 "Bob"; Bob receives 38 "Alice"; Bob sends 24 "Alice", accepted=1; both rows are updated in the database, both receive a new 34 friend list with the other in the soulmate slot and a 39 "married" notice.

## Gotchas

- Online status and room are only revealed to *mutual* friends (or the soulmate). A one-way friend always shows as offline; this is privacy behaviour, not a bug.
- Pending marriage proposals are memory-only and vanish when either player logs out or the server restarts; the answer then fails with `NOT_CONNECTED`.
- `FRIEND_REMOVED` identifies friends by account id, not name; `ContactInfo.id` is the SQLite `rowid` of the account, so it must stay stable.
- The soulmate slot is always the first record, even when empty; dropping the blank record would shift every field the client reads.
- `IGNORE_LIST` has no outcome byte; adding one "for consistency" would break the client parser.
- Many database round trips: `friend_list` does one query per friend plus a `soulmate()` query per row. Fine for hundreds of friends, but it is the first thing to batch if login gets slow.
- Blacklisting does not unfriend; befriending does un-blacklist.
- Avatars are not stored; every row says avatar `0`.
