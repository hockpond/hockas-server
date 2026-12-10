# server/tribes/requests.py

**What this file does.** It contains every tribe request of the Tribulle social protocol: creating a tribe, inviting and answering invitations, leaving, kicking, the tribe window (member list), ranks (assign, add, rename, delete, reorder, change rights), passing the chief role, dissolving, the greeting message, the tribe house map, the history log and tribe chat. Each request function checks the caller's membership and rights, writes through the store (`world.tribes`, see `tribes/store.py`), answers the request with an outcome, and pushes updates to the tribe members who are online. It also has the hooks `social/handlers.py` calls when a member connects, disconnects or changes room. The `REQUESTS` table at the end maps each Tribulle code to its function.

## Where it fits

| Direction | File | What it uses |
|---|---|---|
| imported by | `server/social/handlers.py` (as `tribe_requests`) | `REQUESTS`, `info`, `on_connected`, `on_disconnected`, `on_room_changed` |
| imported by | `tests/test_tribes.py` | `CREATION_COST` |
| depends on | `server/tribes/store.py` | data types, `History`, `Right`, `TribeNameTaken`, and `world.tribes` methods |
| depends on | `server/tribes/members.py` | `membership`, `online`, `online_members`, `find_member`, `several_chiefs` |
| depends on | `server/tribes/house.py` | `house_name`, `is_house_map` |
| depends on | `server/social/tribulle.py` | `tribulle`, `result`, `is_registered`, `is_muted`, `location`, `MAX_MESSAGE`, `OFFLINE`, `TRANSFORMICE` |
| depends on | `server/game/messages.py` | `send_translated` (dissolution notice) |
| depends on | `server/accounts/nicknames.py` | `name_key` |
| depends on | `server/net/opcodes.py`, `server/net/protocol.py` | `Tribulle` codes, `Outgoing.SHOP_CURRENCY`, `Outgoing.LEGACY_TRIBE_HOUSE_MAP_ERROR`, `Packet`, `legacy_packet` |
| state on `World` | `server/game/world.py` | `tribe_invites`: `{invitee key: {inviter key: tribe id}}`; `rooms` (tribe house) |
| state on `Player` | `server/game/player.py` | `tribe_window` (`None` closed, `False` online members, `True` everyone), `inventory.cheese` |

```mermaid
flowchart TB
    handlers[social/handlers.py] -->|"REQUESTS / hooks"| R[tribes/requests.py]
    R --> members[tribes/members.py]
    R --> house[tribes/house.py]
    R --> T[social/tribulle.py]
    R --> store[(tribes/store.py)]
    members --> store
    house --> members
```

## Key ideas

| Term | Meaning |
|---|---|
| Tribe | A player guild: name, greeting, house map, ranks (ordered by position, 0 lowest, `top` = chief rank) and members. Rights are bit flags (see `tribes/store.py.md`). |
| Right check | `rank.has(Right.X)` is true when the rank has X **or** the chief right. |
| Request / sequence / outcome | Each request carries a client sequence number; the server replies with the matching "…_RESULT" code, the sequence and a one-byte outcome (`SUCCESS`, `NO_RIGHTS`, `NOT_IN_TRIBE`, ...). `return result(...)` answers and stops in one line. |
| Tribe window | The client window listing members and ranks (packet `TRIBE`, code 130). The server remembers whether it is open per player (`Player.tribe_window`) so it only pushes the big member list to players who are looking at it. |
| Tribe info (89) | A small packet with the player's own tribe and rank (name + rights). Sent when someone joins/creates/leaves, and to members whose rank changed while their window was closed. |
| Online member | A member who is connected and `tribulle_online` (`members.online_members`). |
| Cheese | The game's basic currency, earned by playing; creating a tribe costs 500 of it. Strawberries ("fraises") are the premium currency. |
| Legacy packet | The game's older text protocol (`legacy_packet`), still used for the "map not found" error. |
| Regular expression | `FORBIDDEN_CHARACTERS` matches `<`, `>`, `"` and the control characters `\x00`–`\x1f`; a name containing any of them is rejected. |
| Lambda | An anonymous one-expression function; used in `REQUESTS` to read the fields in wire order. |

## Walkthrough

### Lines 1–2 — module docstring

```python
"""Tribulle 2 (60,3) tribe requests: creation, invitations, members, ranks and rights, greeting, history and
tribe chat."""
```

- A two-line docstring listing what the file covers.

### Line 4 — postponed annotations

```python
from __future__ import annotations
```

- Hints are strings, so `Player`/`World` can be imported for type checking only.

### Lines 6–25 — imports

```python
import re
from typing import TYPE_CHECKING, Optional, Tuple

from server.accounts.nicknames import name_key
from server.game.messages import send_translated
from server.net.opcodes import Outgoing, Tribulle
from server.net.protocol import Packet, legacy_packet
from server.social.tribulle import (
    MAX_MESSAGE,
    OFFLINE,
    TRANSFORMICE,
    is_muted,
    is_registered,
    location,
    result,
    tribulle,
)
from server.tribes.house import house_name, is_house_map
from server.tribes.members import find_member, membership, online, online_members, several_chiefs
from server.tribes.store import History, Member, Membership, Rank, Right, Tribe, TribeNameTaken
```

- `re` for the forbidden character pattern; typing helpers.
- `name_key` for name comparisons; `send_translated` for one chat notice.
- Codes: `Outgoing` (normal packets) and `Tribulle` (sub-protocol codes and outcomes).
- `Packet` builder and `legacy_packet` (old text protocol).
- The shared Tribulle helpers (lines 13–22 are one import split over several lines).
- `house_name` / `is_house_map` from the tribe house module.
- The membership helpers.
- The store's types and the `TribeNameTaken` exception.

### Lines 27–29 — type-only imports

```python
if TYPE_CHECKING:
    from server.game.player import Player
    from server.game.world import World
```

- `Player` and `World` for hints only (avoids import cycles with `game/`).

### Lines 31–38 — limits and constants

```python
CREATION_COST = 500
MAX_MEMBERS = 2000
MAX_GREETING = 5000
MAX_RANK_NAME = 20
MAX_TRIBE_NAME = 50  # guess: no official limit found
MAX_RANKS = 30  # guess: no official limit found
MAP_NOT_FOUND = 16
FORBIDDEN_CHARACTERS = re.compile(r'[<>"\x00-\x1f]')
```

| Constant | Value | Meaning |
|---|---|---|
| `CREATION_COST` | 500 | cheese needed to create a tribe |
| `MAX_MEMBERS` | 2000 | members per tribe |
| `MAX_GREETING` | 5000 | characters in the greeting message |
| `MAX_RANK_NAME` | 20 | characters in a rank name |
| `MAX_TRIBE_NAME` | 50 | characters in a tribe name (the comment says it's a guess) |
| `MAX_RANKS` | 30 | ranks per tribe (also a guess) |
| `MAP_NOT_FOUND` | 16 | error number put in the legacy "tribe house map" error packet |
| `FORBIDDEN_CHARACTERS` | regex | `<`, `>`, `"` and ASCII control characters; `<`/`>` would likely be read as HTML tags, since the client's chat text uses tags such as `<R>` |

### Lines 41–42 — name validation

```python
def valid_name(name: str, limit: int) -> bool:
    return 0 < len(name) <= limit and not FORBIDDEN_CHARACTERS.search(name)
```

- A name is valid when it is 1 to `limit` characters long and contains no forbidden character. Used for tribe names and rank names. Callers strip spaces first.

### Lines 45–50 — tribe part of a packet

```python
def info(packet: Packet, found: Optional[Membership]) -> Packet:
    """Tribe part of the connection info (3) and of the tribe info (89)."""
    if not found:
        return packet.utf('').int(0).utf('').int(0).utf('').int(0)
    tribe, rank = found
    return packet.utf(tribe.name).int(tribe.id).utf(tribe.greeting).int(tribe.house_map).utf(rank.name).int(rank.rights)
```

- The docstring says where it is used: at the end of the login `CONNECTION_INFO` (3) and in `TRIBE_INFO` (89).
- Without a tribe: empty name, id 0, empty greeting, house map 0, empty rank name, rights 0.
- With a tribe: tribe name, id, greeting, house map code, then the player's own rank name and rights mask.
- `tribe, rank = found` unpacks the `Membership` named tuple.

### Lines 53–54 — send tribe info (89)

```python
def send_info(player: Player) -> None:
    player.send(info(tribulle(Tribulle.TRIBE_INFO), membership(player)))
```

- Sends the player their current tribe/rank, or the empty version if they have none (which is how the client learns it left a tribe after a dissolve).

### Lines 57–61 — one member row

```python
def member_row(packet: Packet, world: World, tribe: Tribe, member: Member) -> Packet:
    player = online(world, member.name)
    packet.int(member.account_id).utf(member.name).byte(player.gender if player else member.gender).int(0)
    packet.int(0 if player else max(1, member.last_seen // 60)).byte(tribe.rank(member.rank_id).position)
    return packet.int(TRANSFORMICE if player else OFFLINE).utf(location(player) if player else '')
```

- Field order: account id (int), name (utf), gender (byte), avatar (int, always 0), last seen (int, minutes), rank position (byte), service (int), room (utf). `tests/test_tribes.py` `read_tribe` reads the same fields.
- Line 58: is that member online right now?
- Line 59: the live gender if online, else the stored one.
- Line 60: last-seen minutes are `0` for online members, else at least `1`. `max(1, ...)` presumably keeps the client from treating an offline member as online (a member who was never seen has `last_seen` 0).
- Line 60 also writes the member's rank **position** (not the rank id) because the client indexes the rank list it receives.
- Line 61: `TRANSFORMICE` (4) and their room for online members; `OFFLINE` (1) and empty for others.

### Lines 64–73 — the tribe window packet (130)

```python
def tribe_packet(world: World, tribe: Tribe, everyone: bool) -> Packet:
    members = [member for member in world.tribes.members(tribe.id) if everyone or online(world, member.name)]
    packet = tribulle(Tribulle.TRIBE).int(tribe.id).utf(tribe.name).utf(tribe.greeting).int(tribe.house_map)
    packet.short(len(members))
    for member in members:
        member_row(packet, world, tribe, member)
    packet.short(len(tribe.ranks))
    for rank in tribe.ranks:
        packet.utf(rank.name).int(rank.rights)
    return packet
```

- Line 65: when `everyone` is true, every member; otherwise only online members.
- Line 66: tribe id, name, greeting, house map.
- Lines 67–69: member count (2 bytes) and rows.
- Lines 70–72: rank count and each rank's name and rights, in position order (lowest first). Member rows refer to ranks by their index in this list.

### Lines 76–87 — refresh open tribe windows

```python
def refresh(world: World, tribe_id: int, ranks_changed_for: Tuple[str, ...] = ()) -> None:
    """Re-sends the tribe to members with the tribe window open (the client opens the window on 130, so never
    to the others); members whose own rank changed with the window closed get their rank via 89."""
    tribe = world.tribes.get(tribe_id)
    if not tribe:
        return
    changed = {name_key(name) for name in ranks_changed_for}
    for player in online_members(world, tribe):
        if player.tribe_window is not None:
            player.send(tribe_packet(world, tribe, player.tribe_window))
        elif name_key(player.name) in changed:
            send_info(player)
```

- The docstring explains the rule: the full list is only sent to members whose window is open, because receiving packet 130 makes the client open the window. Members whose own rank changed while their window was closed get the small info packet (89) instead.
- Line 79: reloads the tribe from the database (it may have changed, or have been dissolved: then nothing is sent).
- Line 82: name keys of the members whose rank changed (the default `()` means none).
- Lines 83–87: for each online member: window open, send 130 (with or without offline members according to their choice); window closed and rank changed, send 89.

### Lines 90–92 — broadcast to the tribe

```python
def broadcast(world: World, tribe: Tribe, packet: Packet) -> None:
    for player in online_members(world, tribe):
        player.send(packet)
```

- Sends one packet to every online member.

### Lines 95–103 — membership check for a request

```python
def membership_with(player: Player, code: int, sequence: int, right: Optional[Right] = None) -> Optional[Membership]:
    found = membership(player)
    if not found:
        result(player, code, sequence, Tribulle.NOT_IN_TRIBE)
        return None
    if right is not None and not found.rank.has(right):
        result(player, code, sequence, Tribulle.NO_RIGHTS)
        return None
    return found
```

- Shared guard at the top of most requests. Not in a tribe: answers `NOT_IN_TRIBE`. A `right` is required and the rank lacks it (chiefs have all rights): answers `NO_RIGHTS`. In both cases returns `None`, so the caller just does `if not found: return`.
- Otherwise returns the `Membership`.

### Lines 106–113 — member connected hook

```python
def on_connected(player: Player) -> None:
    found = membership(player)
    if not found:
        return
    for member in online_members(player.world, found.tribe):
        if member is not player:
            member.send(tribulle(Tribulle.TRIBE_MEMBER_CONNECTED).utf(player.name))
    refresh(player.world, found.tribe.id)
```

- Called by `handlers.on_login` for registered players.
- Every other online member receives `TRIBE_MEMBER_CONNECTED` (88) with the name (the client turns it into a notice), then open windows are refreshed so the row shows online.

### Lines 116–125 — member disconnected hook

```python
def on_disconnected(player: Player) -> None:
    me = name_key(player.name)
    player.world.tribe_invites.pop(me, None)
    for invites in player.world.tribe_invites.values():
        invites.pop(me, None)
    found = membership(player)
    if not found:
        return
    broadcast(player.world, found.tribe, tribulle(Tribulle.TRIBE_MEMBER_DISCONNECTED).utf(player.name))
    refresh(player.world, found.tribe.id)
```

- Called by `handlers.on_logout` after `tribulle_online` was cleared.
- Lines 117–120: pending tribe invitations are dropped in both directions: invitations this player received (pop their entry) and invitations this player sent to anyone (pop their key from every invitee's dict).
- Lines 121–125: if in a tribe, online members get `TRIBE_MEMBER_DISCONNECTED` (90) and open windows refresh. The leaving player is already not `tribulle_online`, so they are not among the recipients.

### Lines 128–138 — member changed room hook

```python
def on_room_changed(player: Player) -> None:
    found = membership(player)
    if not found:
        return
    tribe = found.tribe
    member = find_member(player.world, tribe, player.name)
    if not member:
        return
    for other in online_members(player.world, tribe):
        if other.tribe_window is not None:
            other.send(member_row(tribulle(Tribulle.TRIBE_MEMBER_UPDATED), player.world, tribe, member))
```

- Called by `handlers.on_room_changed`.
- Builds the member's row (with the new room name) and sends it as `TRIBE_MEMBER_UPDATED` (131) to every online member who has the window open, including the player themselves. A small update instead of resending the whole list.

### Lines 141–161 — create a tribe (request 84)

```python
def create(player: Player, sequence: int, name: str) -> None:
    name = name.strip()
    code = Tribulle.CREATE_TRIBE_RESULT
    if not is_registered(player):
        return result(player, code, sequence, Tribulle.IMPOSSIBLE)
    if membership(player):
        return result(player, code, sequence, Tribulle.ALREADY_IN_TRIBE)
    if not valid_name(name, MAX_TRIBE_NAME):
        return result(player, code, sequence, Tribulle.INVALID_NAME)
    if player.inventory.cheese < CREATION_COST:
        return result(player, code, sequence, Tribulle.NOT_ENOUGH_CHEESE)
    try:
        tribe = player.world.tribes.create(name, player.name)
    except TribeNameTaken:
        return result(player, code, sequence, Tribulle.NAME_TAKEN)
    player.inventory.cheese -= CREATION_COST
    player.save_inventory()
    player.send(Packet(Outgoing.SHOP_CURRENCY).int(player.inventory.cheese).int(player.inventory.strawberries))
    player.world.tribes.log(tribe, History.CREATED, auteur=player.name, tribu=tribe.name)
    send_info(player)
    result(player, code, sequence)
```

- Line 142: the name is stripped of surrounding spaces.
- Guests: `IMPOSSIBLE`. Already in a tribe: `ALREADY_IN_TRIBE`. Bad name: `INVALID_NAME`. Fewer than 500 cheese: `NOT_ENOUGH_CHEESE`.
- Lines 152–155: creates the tribe with the player as chief; a duplicate name (case-insensitive) gives `NAME_TAKEN` and nothing is charged.
- Lines 156–158: takes 500 cheese, saves the inventory and sends `SHOP_CURRENCY` `(20, 15)` with the new cheese and strawberry totals so the client's counters update.
- Line 159: history entry "created" with author and tribe name.
- Lines 160–161: sends the new tribe info (89), then the `SUCCESS` result.

### Lines 164–182 — invite to the tribe (request 78)

```python
def invite(player: Player, sequence: int, name: str) -> None:
    code = Tribulle.INVITE_TO_TRIBE_RESULT
    found = membership_with(player, code, sequence, Right.INVITE)
    if not found:
        return
    tribe = found.tribe
    target = online(player.world, name)
    if not target or not is_registered(target):
        return result(player, code, sequence, Tribulle.NOT_CONNECTED)
    if membership(target):
        return result(player, code, sequence, Tribulle.ALREADY_IN_TRIBE)
    if player.world.tribes.member_count(tribe.id) >= MAX_MEMBERS:
        return result(player, code, sequence, Tribulle.LIMIT_REACHED)
    invites = player.world.tribe_invites.setdefault(name_key(target.name), {})
    if tribe.id in invites.values():
        return result(player, code, sequence, Tribulle.PROPOSAL_PENDING)
    invites[name_key(player.name)] = tribe.id
    target.send(tribulle(Tribulle.TRIBE_INVITATION).utf(player.name).utf(tribe.name))
    result(player, code, sequence)
```

- Needs the `INVITE` right.
- The target must be online on the social network and registered (`NOT_CONNECTED`), not already in a tribe (`ALREADY_IN_TRIBE`), and the tribe must have room (`LIMIT_REACHED`).
- Line 177: the target's pending invitations, `{inviter key: tribe id}` (created if missing).
- Lines 178–179: if any member already invited this target to this tribe: `PROPOSAL_PENDING`.
- Line 180: records the invitation from this inviter.
- Line 181: sends `TRIBE_INVITATION` (86) to the target with the inviter's name and the tribe name (an invitation popup).
- Line 182: `SUCCESS` to the inviter.
- A target can hold invitations from several different tribes at once.

### Lines 185–210 — answer an invitation (request 80)

```python
def answer_invite(player: Player, sequence: int, inviter_name: str, accepted: int) -> None:
    code = Tribulle.ANSWER_TRIBE_INVITE_RESULT
    world = player.world
    tribe_id = world.tribe_invites.get(name_key(player.name), {}).pop(name_key(inviter_name), None)
    tribe = world.tribes.get(tribe_id) if tribe_id is not None else None
    if not tribe:
        return result(player, code, sequence, Tribulle.IMPOSSIBLE)
    inviter = online(world, inviter_name)
    if not accepted:
        result(player, code, sequence)
        if inviter:
            inviter.send(tribulle(Tribulle.TRIBE_INVITE_ANSWERED).utf(player.name).byte(0))
        return
    if membership(player):
        return result(player, code, sequence, Tribulle.ALREADY_IN_TRIBE)
    if world.tribes.member_count(tribe.id) >= MAX_MEMBERS:
        return result(player, code, sequence, Tribulle.LIMIT_REACHED)
    world.tribes.add_member(tribe, player.name)
    world.tribe_invites.pop(name_key(player.name), None)
    world.tribes.log(tribe, History.JOINED, auteur=inviter.name if inviter else inviter_name, membreAjoute=player.name)
    result(player, code, sequence)
    send_info(player)
    broadcast(world, tribe, tribulle(Tribulle.TRIBE_MEMBER_JOINED).utf(player.name))
    if inviter:
        inviter.send(tribulle(Tribulle.TRIBE_INVITE_ANSWERED).utf(player.name).byte(1))
    refresh(world, tribe.id)
```

- Line 188: takes (and removes) the invitation from that inviter. Removing it first means it can't be used twice.
- Lines 189–191: no such invitation, or the tribe was dissolved since: `IMPOSSIBLE`.
- Lines 192–197: refusal: `SUCCESS` to the answerer and, if the inviter is online, `TRIBE_INVITE_ANSWERED` (87) with the answerer's name and `0`.
- Lines 198–201: on acceptance, re-checks that the player has not joined another tribe meanwhile and that the tribe is not full.
- Line 202: adds the player at the "new member" rank.
- Line 203: drops every other pending invitation for this player.
- Line 204: history entry "joined"; the author is the inviter's current display name if online, otherwise the name as the client sent it.
- Lines 205–210: `SUCCESS`; tribe info (89) to the new member; `TRIBE_MEMBER_JOINED` (91) to every online member (the new one included); `87` with `1` to the inviter; refresh open windows.

### Lines 213–228 — leave the tribe (request 82)

```python
def leave(player: Player, sequence: int) -> None:
    code = Tribulle.LEAVE_TRIBE_RESULT
    found = membership_with(player, code, sequence)
    if not found:
        return
    tribe, rank = found
    if rank.is_chief and not several_chiefs(player.world, tribe):
        return result(player, code, sequence, Tribulle.IMPOSSIBLE)
    members = online_members(player.world, tribe)
    player.world.tribes.remove_member(player.name)
    player.world.tribes.log(tribe, History.LEFT, membreParti=player.name)
    player.tribe_window = None
    for member in members:
        member.send(tribulle(Tribulle.TRIBE_MEMBER_LEFT).utf(player.name))
    result(player, code, sequence)
    refresh(player.world, tribe.id)
```

- Must be a member.
- The only chief can't leave (`IMPOSSIBLE`): the tribe would be left without anyone holding the chief right. They must designate another chief or dissolve.
- Line 221: online members are captured **before** removal, so the leaver also receives the notice below.
- Lines 222–224: removes the membership, logs "left", closes the leaver's window state.
- Lines 225–226: `TRIBE_MEMBER_LEFT` (92) with the leaver's name to everyone captured (receiving it with their own name makes the client close the tribe tab, see the comment in `dissolve`).
- Lines 227–228: `SUCCESS` and refresh the remaining members' windows.

### Lines 231–251 — kick a member (request 104)

```python
def kick(player: Player, sequence: int, name: str) -> None:
    code = Tribulle.KICK_TRIBE_MEMBER_RESULT
    found = membership_with(player, code, sequence, Right.KICK)
    if not found:
        return
    tribe, rank = found
    member = find_member(player.world, tribe, name)
    if member and tribe.rank(member.rank_id).position >= rank.position:
        return result(player, code, sequence, Tribulle.NO_RIGHTS)
    if not member:
        return result(player, code, sequence, Tribulle.IMPOSSIBLE)
    members = online_members(player.world, tribe)
    player.world.tribes.remove_member(member.name)
    player.world.tribes.log(tribe, History.KICKED, auteur=player.name, membreExclu=member.name)
    kicked = online(player.world, member.name)
    if kicked:
        kicked.tribe_window = None
    for other in members:
        other.send(tribulle(Tribulle.TRIBE_MEMBER_KICKED).utf(member.name).utf(player.name))
    result(player, code, sequence)
    refresh(player.world, tribe.id)
```

- Needs the `KICK` right.
- Line 237–239: a member whose rank is at the same position or higher than the kicker's can't be kicked (`NO_RIGHTS`). This also prevents kicking yourself.
- Lines 240–241: unknown name: `IMPOSSIBLE`. (The rank check comes first only because it needs `member`; for an unknown name it is skipped.)
- Line 242: online members captured before removal, so the kicked player also hears about it.
- Lines 243–244: remove and log "kicked" (author and excluded member).
- Lines 245–247: if the kicked player is online, their window state is closed.
- Lines 248–249: `TRIBE_MEMBER_KICKED` (93) with the kicked name and the kicker's name.
- Lines 250–251: `SUCCESS` and refresh.

### Lines 254–266 — change the greeting (request 98)

```python
def change_greeting(player: Player, sequence: int, greeting: str) -> None:
    code = Tribulle.CHANGE_TRIBE_GREETING_RESULT
    found = membership_with(player, code, sequence, Right.GREETING)
    if not found:
        return
    tribe = found.tribe
    if len(greeting) > MAX_GREETING:
        return result(player, code, sequence, Tribulle.TOO_LONG)
    player.world.tribes.set_greeting(tribe, greeting)
    player.world.tribes.log(tribe, History.GREETING_CHANGED, auteur=player.name)
    broadcast(player.world, tribe, tribulle(Tribulle.TRIBE_GREETING_CHANGED).utf(player.name).utf(greeting))
    refresh(player.world, tribe.id)
    result(player, code, sequence)
```

- Needs the `GREETING` right. Longer than 5000 characters: `TOO_LONG`. The text is not stripped or filtered otherwise.
- Stores it, logs "greeting changed" (author only), sends `TRIBE_GREETING_CHANGED` (125) with the author and the new text to every online member, refreshes windows, then answers `SUCCESS`.

### Lines 269–284 — change the tribe house map (request 102)

```python
def change_house_map(player: Player, sequence: int, map_code: int) -> None:
    code = Tribulle.CHANGE_TRIBE_HOUSE_MAP_RESULT
    found = membership_with(player, code, sequence, Right.HOUSE_MAP)
    if not found:
        return
    tribe = found.tribe
    if not is_house_map(player.world, map_code):
        player.send(legacy_packet(Outgoing.LEGACY_TRIBE_HOUSE_MAP_ERROR, MAP_NOT_FOUND))
        return result(player, code, sequence, Tribulle.NO_RIGHTS)  # the client stays silent on 16
    player.world.tribes.set_house_map(tribe, map_code)
    player.world.tribes.log(tribe, History.HOUSE_CHANGED, auteur=player.name, code=map_code)
    refresh(player.world, tribe.id)
    result(player, code, sequence)
    house = player.world.rooms.get(house_name(tribe))
    if house and house.players:
        house.skip_to_map(map_code)
```

- Needs the `HOUSE_MAP` right.
- Lines 275–277: for a map that can't be a house (see `house.is_house_map`), sends the legacy error packet `(16, 4)` with `16` (the error the player actually sees) and answers outcome `NO_RIGHTS`. As the inline comment says, the client shows nothing for that outcome, so the player sees just one error. `NO_RIGHTS` is also the number 16, but that is a coincidence of two different tables.
- Lines 278–281: stores the map, logs "house changed" with the code, refreshes windows (the packet carries the house map), answers `SUCCESS`.
- Lines 282–284: if someone is in the house right now, the room jumps to the new map immediately (`Room.skip_to_map` ends the current round).

### Lines 287–293 — open the tribe window (request 108)

```python
def open_window(player: Player, sequence: int, everyone: int) -> None:
    found = membership_with(player, Tribulle.OPEN_TRIBE_RESULT, sequence)
    if not found:
        return
    player.tribe_window = bool(everyone)
    player.send(tribe_packet(player.world, found.tribe, player.tribe_window))
    result(player, Tribulle.OPEN_TRIBE_RESULT, sequence)
```

- Must be a member.
- `everyone` (a byte) chooses "all members" (`True`) or "online only" (`False`); the choice is remembered in `tribe_window` for future refreshes.
- Sends the window packet (130) first, then `OPEN_TRIBE_RESULT` (109).

### Lines 296–298 — close the tribe window (request 110)

```python
def close_window(player: Player, sequence: int) -> None:
    player.tribe_window = None
    result(player, Tribulle.CLOSE_TRIBE_RESULT, sequence)
```

- Forgets the window state (no more 130 pushes) and answers `SUCCESS`. Works even for non-members.

### Lines 301–306 — apply a rank change

```python
def tell_rank(player: Player, tribe: Tribe, member: Member, rank: Rank) -> None:
    player.world.tribes.set_rank(member.name, rank)
    player.world.tribes.log(tribe, History.RANK_CHANGED, auteur=player.name, cible=member.name, rang=rank.name)
    broadcast(
        player.world, tribe, tribulle(Tribulle.TRIBE_RANK_CHANGED).utf(player.name).utf(member.name).utf(rank.name)
    )
```

- Shared by `assign_rank` and `designate_chief`.
- Stores the new rank, logs "rank changed" (author, target, rank name) and sends `TRIBE_RANK_CHANGED` (124) with author, member and new rank name to every online member.
- Does not refresh windows; callers do it once after all changes.

### Lines 309–329 — assign a rank to a member (request 112)

```python
def assign_rank(player: Player, sequence: int, name: str, position: int) -> None:
    code = Tribulle.ASSIGN_TRIBE_RANK_RESULT
    found = membership_with(player, code, sequence)
    if not found:
        return
    tribe, rank = found
    member = find_member(player.world, tribe, name)
    if not member or not 0 <= position < len(tribe.ranks):
        return result(player, code, sequence, Tribulle.IMPOSSIBLE)
    current, new = tribe.rank(member.rank_id), tribe.ranks[position]
    if name_key(member.name) == name_key(player.name):
        allowed = rank.is_chief and several_chiefs(player.world, tribe)  # official: chiefs of a multi-chief tribe
    else:
        allowed = rank.has(Right.ASSIGN_RANKS) and current.position < rank.position and position < rank.position
    if not allowed:
        return result(player, code, sequence, Tribulle.NO_RIGHTS)
    if new.id == current.id:
        return result(player, code, sequence, Tribulle.RANK_UNCHANGED)
    tell_rank(player, tribe, member, new)
    refresh(player.world, tribe.id, (member.name,))
    result(player, code, sequence)
```

- Must be a member (the needed right depends on the case, so it is checked below).
- Lines 315–317: unknown member, or a position outside `0..len(ranks)-1`: `IMPOSSIBLE`.
- Line 318: the member's current rank and the requested one.
- Lines 319–320: changing your **own** rank is only allowed for a chief in a tribe with several chiefs (the comment notes this matches the official game). That lets a co-chief step down without leaving the tribe chiefless.
- Line 322: changing someone else needs `ASSIGN_RANKS`, and both the member's current rank and the new rank must be strictly below your own. So nobody can promote to their own level or above, and a chief can't make another chief this way (that is `designate_chief`).
- Lines 323–326: not allowed: `NO_RIGHTS`; same rank as before: `RANK_UNCHANGED`.
- Lines 327–329: apply, refresh (the member gets 89 if their window is closed), `SUCCESS`.

### Lines 332–349 — which rank may be edited?

```python
def rank_to_edit(
    player: Player, sequence: int, code: int, position: int, fixed_ends: bool = True
) -> Optional[Tuple[Tribe, Rank, Rank]]:
    """The caller's tribe, own rank and the rank at `position`, when they may edit it (else answers `code`).
    The new member rank (0) and the chief rank (top) are fixed unless `fixed_ends` is False."""
    found = membership_with(player, code, sequence, Right.EDIT_RANKS)
    if not found:
        return None
    tribe, rank = found
    lowest, highest = (1, tribe.top - 1) if fixed_ends else (0, tribe.top)
    if not lowest <= position <= highest:
        result(player, code, sequence, Tribulle.IMPOSSIBLE)
        return None
    target = tribe.ranks[position]
    if target.position >= rank.position and not rank.is_chief:
        result(player, code, sequence, Tribulle.NO_RIGHTS)
        return None
    return tribe, rank, target
```

- Shared guard for rank editing requests; returns `(tribe, caller's rank, rank to edit)` or answers `code` with an error and returns `None`.
- The docstring: needs `EDIT_RANKS`; by default the lowest rank (0, new member) and the top rank (chief) can't be edited; `fixed_ends=False` lifts that (used for renaming).
- Lines 341–344: positions outside the allowed range: `IMPOSSIBLE`.
- Lines 345–348: non-chiefs can only edit ranks strictly below their own (`NO_RIGHTS`); chiefs can edit any rank in range.

### Lines 352–363 — change one right of a rank (request 114)

```python
def change_right(player: Player, sequence: int, position: int, right: int, remove: int) -> None:
    code = Tribulle.CHANGE_RANK_PERMISSION_RESULT
    found = rank_to_edit(player, sequence, code, position)
    if not found:
        return
    tribe, rank, target = found
    if not Right.CHIEF <= right <= Right.FORUM or (right == Right.CHIEF and not rank.is_chief):
        return result(player, code, sequence, Tribulle.NO_RIGHTS)
    rights = target.rights & ~(1 << right) if remove else target.rights | 1 << right
    player.world.tribes.set_rights(target, rights)
    refresh(player.world, tribe.id, holders(player.world, tribe, target))
    result(player, code, sequence)
```

- Uses `rank_to_edit` (ends fixed, so rights of "new member" and of the chief rank never change).
- Line 358: the right number must be between `CHIEF` (1) and `FORUM` (10), and only a chief may grant or remove the chief right; else `NO_RIGHTS`.
- Line 360: `remove` true clears the bit (`& ~(1 << right)`), false sets it (`| 1 << right`). Operator precedence: `<<` binds tighter than `|`, so `rights | 1 << right` means `rights | (1 << right)`.
- Lines 361–363: stores it, refreshes (holders of that rank with a closed window get 89, since their rights changed), `SUCCESS`.
- Granting `CHIEF` to a middle rank makes every holder a chief, which is one way a tribe gets "several chiefs".

### Lines 366–367 — holders of a rank

```python
def holders(world: World, tribe: Tribe, rank: Rank) -> Tuple[str, ...]:
    return tuple(member.name for member in world.tribes.members(tribe.id) if member.rank_id == rank.id)
```

- Names of all members currently at that rank, as a tuple for `refresh`.

### Lines 370–375 — rank name check

```python
def check_rank_name(tribe: Tribe, name: str, renamed: Optional[Rank] = None) -> int:
    if not valid_name(name, MAX_RANK_NAME):
        return Tribulle.INVALID_NAME
    if any(rank.name.lower() == name.lower() and rank is not renamed for rank in tribe.ranks):
        return Tribulle.NAME_TAKEN
    return Tribulle.SUCCESS
```

- Invalid (empty, too long, forbidden characters): `INVALID_NAME`.
- Another rank already has that name, ignoring case: `NAME_TAKEN`. When renaming, the rank being renamed is excluded (`rank is not renamed` compares object identity), so you can change only the case of a name.
- Otherwise `SUCCESS`.

### Lines 378–390 — rename a rank (request 116)

```python
def rename_rank(player: Player, sequence: int, position: int, name: str) -> None:
    code = Tribulle.RENAME_TRIBE_RANK_RESULT
    found = rank_to_edit(player, sequence, code, position, fixed_ends=False)
    if not found:
        return
    tribe, _, target = found
    name = name.strip()
    outcome = check_rank_name(tribe, name, target)
    if outcome != Tribulle.SUCCESS:
        return result(player, code, sequence, outcome)
    player.world.tribes.rename_rank(target, name)
    refresh(player.world, tribe.id, holders(player.world, tribe, target))
    result(player, code, sequence)
```

- `fixed_ends=False`: any position may be renamed, including "new member" and the chief rank (still subject to the "strictly below me unless chief" rule, so only chiefs rename the chief rank).
- Strips the name, validates it, renames, refreshes (holders with closed windows get 89 because their rank name changed), `SUCCESS`.

### Lines 393–407 — add a rank (request 118)

```python
def add_rank(player: Player, sequence: int, name: str) -> None:
    code = Tribulle.ADD_TRIBE_RANK_RESULT
    found = membership_with(player, code, sequence, Right.EDIT_RANKS)
    if not found:
        return
    tribe = found.tribe
    name = name.strip()
    outcome = check_rank_name(tribe, name)
    if outcome != Tribulle.SUCCESS:
        return result(player, code, sequence, outcome)
    if len(tribe.ranks) >= MAX_RANKS:
        return result(player, code, sequence, Tribulle.LIMIT_REACHED)
    player.world.tribes.add_rank(tribe, name)
    refresh(player.world, tribe.id)
    result(player, code, sequence)
```

- Needs `EDIT_RANKS`. Validates the name (`INVALID_NAME`/`NAME_TAKEN`) and the 30-rank limit (`LIMIT_REACHED`).
- The store inserts it at position 1, just above "new member", with no rights. Refresh and `SUCCESS`.

### Lines 410–418 — delete a rank (request 120)

```python
def delete_rank(player: Player, sequence: int, position: int) -> None:
    code = Tribulle.DELETE_TRIBE_RANK_RESULT
    found = rank_to_edit(player, sequence, code, position)
    if not found:
        return
    tribe, _, target = found
    demoted = player.world.tribes.delete_rank(tribe, target)
    refresh(player.world, tribe.id, tuple(demoted))
    result(player, code, sequence)
```

- Uses `rank_to_edit` (can't delete "new member" or the chief rank).
- The store moves the rank's members one rank down and returns their names; they are refreshed as "rank changed".
- No history entry is written for the demotions.

### Lines 421–435 — swap two adjacent ranks (request 122)

```python
def swap_ranks(player: Player, sequence: int, first: int, second: int) -> None:
    code = Tribulle.SWAP_TRIBE_RANKS_RESULT
    found = rank_to_edit(player, sequence, code, first)
    if not found:
        return
    if abs(first - second) != 1:
        return result(player, code, sequence, Tribulle.IMPOSSIBLE)
    other = rank_to_edit(player, sequence, code, second)
    if not other:
        return
    tribe, _, first_rank = found
    second_rank = other[2]
    player.world.tribes.swap_ranks(first_rank, second_rank)
    refresh(player.world, tribe.id)
    result(player, code, sequence)
```

- Both positions must pass `rank_to_edit` (so neither end rank can move) and must be next to each other (`IMPOSSIBLE` otherwise).
- Line 428: if the second check fails, it has already answered; the function just returns.
- Lines 431–435: swaps the positions in the database, refreshes, `SUCCESS`. Members keep their rank ids, so they move with their rank.

### Lines 438–453 — hand over the chief role (request 126)

```python
def designate_chief(player: Player, sequence: int, name: str) -> None:
    code = Tribulle.DESIGNATE_TRIBE_CHIEF_RESULT
    found = membership_with(player, code, sequence, Right.CHIEF)
    if not found:
        return
    tribe = found.tribe
    if several_chiefs(player.world, tribe):
        return result(player, code, sequence, Tribulle.NO_RIGHTS)
    member = find_member(player.world, tribe, name)
    me = find_member(player.world, tribe, player.name)
    if not member or not me or member == me:
        return result(player, code, sequence, Tribulle.IMPOSSIBLE)
    tell_rank(player, tribe, member, tribe.ranks[tribe.top])
    tell_rank(player, tribe, me, tribe.ranks[tribe.top - 1])
    refresh(player.world, tribe.id, (member.name, me.name))
    result(player, code, sequence)
```

- Needs the chief right, and the tribe must have a single chief (`NO_RIGHTS` otherwise).
- Lines 446–449: both the target and the caller must be found as members, and they must differ (`member == me` compares the dataclass fields): else `IMPOSSIBLE`.
- Lines 450–451: the target goes to the top rank, the caller goes one rank down. Two history entries and two `124` broadcasts.
- Lines 452–453: refresh (both get 89 if their window is closed) and `SUCCESS`.

### Lines 456–473 — dissolve the tribe (request 128)

```python
def dissolve(player: Player, sequence: int) -> None:
    code = Tribulle.DISSOLVE_TRIBE_RESULT
    found = membership_with(player, code, sequence, Right.CHIEF)
    if not found:
        return
    tribe = found.tribe
    if several_chiefs(player.world, tribe):
        return result(player, code, sequence, Tribulle.SEVERAL_CHIEFS)
    members = online_members(player.world, tribe)
    player.world.tribes.dissolve(tribe)
    for member in members:
        member.tribe_window = None
        # "left the tribe" with their own name closes the tribe tab and window
        member.send(tribulle(Tribulle.TRIBE_MEMBER_LEFT).utf(member.name))
        send_info(member)
        if member is not player:
            send_translated(member, 'chat.tribu.signaleDissolutionTribu')
    result(player, code, sequence)
```

- Needs the chief right; with several chiefs: `SEVERAL_CHIEFS` (one chief alone can't destroy a shared tribe).
- Line 464: online members captured before the delete.
- Line 465: deletes members, ranks, history and the tribe itself.
- Lines 466–472: for each online member: forget the window, send `TRIBE_MEMBER_LEFT` with **their own** name (the comment explains: that makes the client close the tribe tab and window), send the now-empty tribe info (89), and, except for the chief who did it, a translated chat notice that the tribe was dissolved.
- Line 473: `SUCCESS`.
- Offline members simply find no tribe at their next login. Pending invitations to the dissolved tribe fail later with `IMPOSSIBLE` in `answer_invite`.

### Lines 476–482 — history page (request 132)

```python
def history(player: Player, sequence: int, start: int, count: int) -> None:
    found = membership(player)
    entries, total = player.world.tribes.history(found.tribe, start, count) if found else ([], 0)
    packet = tribulle(Tribulle.TRIBE_HISTORY_RESULT).int(sequence).short(len(entries))
    for entry in entries:
        packet.int(entry.time // 60).int(entry.kind).utf(entry.payload)
    player.send(packet.int(total))
```

- No membership guard with outcome: a non-member gets an empty page with total 0.
- `start` and `count` come from the client (the store clamps negatives).
- Reply `TRIBE_HISTORY_RESULT` (133): sequence, number of entries, then each entry as time in minutes, kind and JSON payload text, and finally the total number of entries. There is no outcome byte.

### Lines 485–497 — tribe chat (request 50)

```python
def message(player: Player, sequence: int, text: str) -> None:
    code = Tribulle.TRIBE_MESSAGE_RESULT
    found = membership_with(player, code, sequence)
    if not found:
        return
    if is_muted(player):
        return result(player, code, sequence, Tribulle.MUTED)
    text = text.strip()
    if len(text) > MAX_MESSAGE:
        return result(player, code, sequence, Tribulle.TOO_LONG)
    result(player, code, sequence)
    if text:
        broadcast(player.world, found.tribe, tribulle(Tribulle.TRIBE_MESSAGE).utf(player.name).utf(text))
```

- Must be a member; muted players get `MUTED`; longer than 255 characters after stripping: `TOO_LONG`.
- `SUCCESS` is answered first; an empty message stops there.
- Otherwise `TRIBE_MESSAGE` (65) with sender name and text goes to every online member, sender included. Unlike whispers and channels there is no community field.

### Lines 500–524 — request table

```python
REQUESTS = {
    Tribulle.CREATE_TRIBE: lambda player, packet: create(player, packet.int(), packet.utf()),
    Tribulle.INVITE_TO_TRIBE: lambda player, packet: invite(player, packet.int(), packet.utf()),
    Tribulle.ANSWER_TRIBE_INVITE: lambda player, packet: answer_invite(
        player, packet.int(), packet.utf(), packet.byte()
    ),
    Tribulle.LEAVE_TRIBE: lambda player, packet: leave(player, packet.int()),
    Tribulle.KICK_TRIBE_MEMBER: lambda player, packet: kick(player, packet.int(), packet.utf()),
    Tribulle.CHANGE_TRIBE_GREETING: lambda player, packet: change_greeting(player, packet.int(), packet.utf()),
    Tribulle.CHANGE_TRIBE_HOUSE_MAP: lambda player, packet: change_house_map(player, packet.int(), packet.int()),
    Tribulle.OPEN_TRIBE: lambda player, packet: open_window(player, packet.int(), packet.byte()),
    Tribulle.CLOSE_TRIBE: lambda player, packet: close_window(player, packet.int()),
    Tribulle.ASSIGN_TRIBE_RANK: lambda player, packet: assign_rank(player, packet.int(), packet.utf(), packet.byte()),
    Tribulle.CHANGE_RANK_PERMISSION: lambda player, packet: change_right(
        player, packet.int(), packet.byte(), packet.int(), packet.byte()
    ),
    Tribulle.RENAME_TRIBE_RANK: lambda player, packet: rename_rank(player, packet.int(), packet.byte(), packet.utf()),
    Tribulle.ADD_TRIBE_RANK: lambda player, packet: add_rank(player, packet.int(), packet.utf()),
    Tribulle.DELETE_TRIBE_RANK: lambda player, packet: delete_rank(player, packet.int(), packet.byte()),
    Tribulle.SWAP_TRIBE_RANKS: lambda player, packet: swap_ranks(player, packet.int(), packet.byte(), packet.byte()),
    Tribulle.DESIGNATE_TRIBE_CHIEF: lambda player, packet: designate_chief(player, packet.int(), packet.utf()),
    Tribulle.DISSOLVE_TRIBE: lambda player, packet: dissolve(player, packet.int()),
    Tribulle.TRIBE_HISTORY: lambda player, packet: history(player, packet.int(), packet.int(), packet.int()),
    Tribulle.SEND_TRIBE_MESSAGE: lambda player, packet: message(player, packet.int(), packet.utf()),
}
```

- Maps each Tribulle code to a lambda that reads the request fields in wire order (sequence first) and calls the function. Some entries are split over several lines by the formatter.
- `packet.byte()` is signed (-128..127); negative positions are rejected by the range checks.

| Code | Request | Fields after the sequence | Handler |
|---|---|---|---|
| 84 | `CREATE_TRIBE` | utf name | `create` |
| 78 | `INVITE_TO_TRIBE` | utf name | `invite` |
| 80 | `ANSWER_TRIBE_INVITE` | utf inviter, byte accepted | `answer_invite` |
| 82 | `LEAVE_TRIBE` | none | `leave` |
| 104 | `KICK_TRIBE_MEMBER` | utf name | `kick` |
| 98 | `CHANGE_TRIBE_GREETING` | utf greeting | `change_greeting` |
| 102 | `CHANGE_TRIBE_HOUSE_MAP` | int map code | `change_house_map` |
| 108 | `OPEN_TRIBE` | byte everyone | `open_window` |
| 110 | `CLOSE_TRIBE` | none | `close_window` |
| 112 | `ASSIGN_TRIBE_RANK` | utf name, byte position | `assign_rank` |
| 114 | `CHANGE_RANK_PERMISSION` | byte position, int right, byte remove | `change_right` |
| 116 | `RENAME_TRIBE_RANK` | byte position, utf name | `rename_rank` |
| 118 | `ADD_TRIBE_RANK` | utf name | `add_rank` |
| 120 | `DELETE_TRIBE_RANK` | byte position | `delete_rank` |
| 122 | `SWAP_TRIBE_RANKS` | byte first, byte second | `swap_ranks` |
| 126 | `DESIGNATE_TRIBE_CHIEF` | utf name | `designate_chief` |
| 128 | `DISSOLVE_TRIBE` | none | `dissolve` |
| 132 | `TRIBE_HISTORY` | int start, int count | `history` |
| 50 | `SEND_TRIBE_MESSAGE` | utf text | `message` |

## How it behaves at runtime

Chief (500 cheese) creates "Cheesers" and recruits Mouse (this is the setup `tribe_with_member` in `tests/test_tribes.py`):

```mermaid
sequenceDiagram
    participant C as Chief
    participant S as requests.py
    participant DB as tribes store
    participant M as Mouse
    C->>S: 84 CREATE_TRIBE seq 1 "Cheesers"
    S->>DB: create + log CREATED
    S-->>C: (20,15) cheese 0, strawberries
    S-->>C: 89 tribe info (Cheesers, chief rank, all rights)
    S-->>C: 85 seq 1 SUCCESS
    C->>S: 78 INVITE seq 2 "Mouse"
    S-->>M: 86 "Chief#1234", "Cheesers"
    S-->>C: 79 seq 2 SUCCESS
    M->>S: 80 ANSWER seq 3 "Chief#1234", 1
    S->>DB: add_member + log JOINED
    S-->>M: 81 seq 3 SUCCESS
    S-->>M: 89 tribe info (new member rank)
    S-->>C: 91 "Mouse#1234" (also to Mouse)
    S-->>C: 87 "Mouse#1234", 1
    Note over S: refresh: members with the window open get 130
```

Later, Mouse opens the tribe window (108, everyone=1): Mouse gets 130 with both members and the eleven ranks, then 109 `SUCCESS`. When Chief changes room, Mouse receives 131 with Chief's new room.

## Gotchas

- Outcome codes are reused loosely: an invalid house map answers `NO_RIGHTS` on purpose (silent in the client) because the visible error is the legacy packet.
- `refresh` only pushes the full list to players with the window open; sending 130 to others would pop the window open on their screen.
- Several "result after side effects" orders matter to the client (e.g. `create` sends 89 before 85, `open_window` sends 130 before 109). Keep them when refactoring.
- Every request re-reads the database many times (membership, members list, refresh per online member). It is simple and correct for one asyncio thread, but check-then-write sequences are not transactions; running handlers concurrently would need real locking.
- Tribe invitations live in memory and are cleared when either side disconnects or when the invitee joins a tribe.
- The sole chief can neither leave nor be kicked (nobody ranks above them); with several chiefs, a chief can't dissolve or designate another chief but can step down via `assign_rank`.
- `MAX_TRIBE_NAME` and `MAX_RANKS` are guesses, not official limits.
- `history` and `message`/`TRIBE_MESSAGE` packets have their own layouts (no outcome byte in history, no community in tribe chat); don't "fix" them to look like the others.
