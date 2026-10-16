# server/consumables/trade.py

**What this file does.** It implements player-to-player **trades** of consumables (packets `31,5` to `31,10`). Two mice in the same room ask each other to trade; when both have asked, a trade window opens. Each side adds or removes items from its offer, ticks "ready", and when both are ready the server re-checks everything and swaps the items atomically in memory, then saves both bags. The file holds the state machine (`Trade` objects plus a per-world dict of pending requests) and all the packets it sends; the thin packet handlers that call it are in `server/consumables/handlers.py`.

## Where it fits

| Direction | File | What it uses |
|---|---|---|
| imported by | `server/consumables/handlers.py` | `request_trade`, `decline_trade`, `change_offer`, `set_ready` |
| imported by | `server/game/player.py` | `Trade` (type of `player.trade`), `forget` (called in `join_room` and `on_disconnected`) |
| tested by | `tests/test_inventory.py` | `test_trade`, `test_trade_declined_and_refused` |
| depends on | `server/consumables/items.py` | `CATALOG` (max and tradable flags), `save`, `send_inventory` |
| depends on | `server/accounts/nicknames.py` | `name_key` (name without `#tag`, lower case) |
| depends on | `server/net/opcodes.py`, `server/net/protocol.py` | `Outgoing.TRADE_*` codes, `Packet` |
| depends on (runtime) | `server/game/world.py` | `world.trade_requests: Dict[int, int]` and `world.find_player` |

```mermaid
flowchart LR
    client((Client)) -->|31,5 / 31,6 / 31,8 / 31,9| handlers[consumables/handlers.py]
    handlers --> trade[consumables/trade.py]
    player[game/player.py] -->|forget on room change / disconnect| trade
    trade --> items[consumables/items.py]
    trade -->|world.trade_requests| world[game/world.py]
```

## Key ideas

| Term | Meaning |
|---|---|
| Trade request | "I want to trade with X". Stored as `world.trade_requests[requester_id] = target_id`. A trade starts when the target sends a request back. |
| Offer | What one side puts on the table: `{item_id: amount}`. Kept in `Trade.offers[player_id]`. |
| Ready | The "accept" tick of each side. Any change to any offer clears both ticks so nobody is tricked by a last-second swap. |
| Transfer | A tuple `(giver, taker, offer)`. A trade has two transfers, one per direction. |
| Name key | `name_key("Mouse#1234")` is `"mouse"`: the base name in lower case, used for case-insensitive matching. |
| Display name | `player.display_name` — the name shown in the room; a FunCorp nickname can replace the real name. |
| dataclass / `field(default_factory=dict)` | Auto-generated `__init__`; each `Trade` gets its own fresh dicts. |
| `range(8)` unpacking | A quick way to give eight names the values 0..7, like a small enum. |

## Walkthrough

### Line 1 — Module docstring

```python
"""Consumable trades between two players of the same room (31,5-9)."""
```

- Trades happen between two players in the same room, on packet codes 31,5 to 31,9 (31,10 is the "done" reply).

### Line 3 — Postponed annotations

```python
from __future__ import annotations
```

- Type hints are not evaluated at runtime, so `Player` can be named without importing it for real.

### Lines 5–6 — Standard library imports

```python
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Dict, List, Optional, Tuple
```

- `dataclass`/`field` for the `Trade` class; typing helpers for hints.

### Lines 8–11 — Project imports

```python
from server.accounts.nicknames import name_key
from server.consumables.items import CATALOG, save, send_inventory
from server.net.opcodes import Outgoing
from server.net.protocol import Packet
```

- `name_key` normalises names.
- From the bag module: the catalog, the save helper and the full-inventory packet.
- Packet codes and the packet builder.

### Lines 13–14 — Type-only import

```python
if TYPE_CHECKING:
    from server.game.player import Player
```

- Avoids an import cycle: `server/game/player.py` imports this module.

### Lines 16–17 — Limits

```python
MAX_TRADE_ITEMS = 5
BULK_STEP = 10
```

- `MAX_TRADE_ITEMS = 5`: at most 5 *different* items per offer (any amount of each).
- `BULK_STEP = 10`: a "bulk" click (the client sends a flag, typically shift-click) moves 10 at a time instead of 1.

### Line 19 — `Transfer` type alias

```python
Transfer = Tuple['Player', 'Player', Dict[int, int]]
```

- Shorthand for `(giver, taker, {item_id: amount})`. The quotes around `'Player'` are needed because aliases are real runtime expressions, unlike annotations.

### Lines 22–23 — Cancel reasons

```python
class TradeError:
    BUSY, DECLINED, ENDED, OTHER_ROOM, DONE, SHAMAN, OFFLINE, INTERNAL = range(8)
```

- Values sent as the last byte of `TRADE_CANCELLED` (31,6). The client turns each into a message.

| Name | Value | Sent when |
|---|---|---|
| `BUSY` | 0 | one side is already trading |
| `DECLINED` | 1 | the target declined the request |
| `ENDED` | 2 | a running trade was closed (decline in the window, leaving the room, disconnect) |
| `OTHER_ROOM` | 3 | target is online but in another room |
| `DONE` | 4 | defined, not used in this file |
| `SHAMAN` | 5 | target is the shaman; also reused for a *silent* decline (see `decline_trade`) |
| `OFFLINE` | 6 | no such player online |
| `INTERNAL` | 7 | guests involved, or the final check failed |

### Lines 26–30 — `Trade` state

```python
@dataclass
class Trade:
    players: List[Player]
    offers: Dict[int, Dict[int, int]] = field(default_factory=dict)
    ready: Dict[int, bool] = field(default_factory=dict)
```

- `players`: the two traders. `offers`: player id → offer dict. `ready`: player id → tick.
- Both players point to the *same* `Trade` object through `player.trade`.

### Lines 32–33 — `Trade.partner`

```python
    def partner(self, player: Player) -> Player:
        return self.players[1] if self.players[0] is player else self.players[0]
```

- Returns the other trader. Uses `is` (identity), which is right because each connection has one `Player` object.

### Lines 35–36 — `Trade.offer`

```python
    def offer(self, player: Player) -> Dict[int, int]:
        return self.offers.setdefault(player.id, {})
```

- Returns this player's offer dict, creating an empty one on first use (`setdefault`).

### Lines 39–40 — `trade_error`

```python
def trade_error(player: Player, name: str, reason: int) -> None:
    player.send(Packet(Outgoing.TRADE_CANCELLED).utf(name).byte(reason))
```

- Sends `TRADE_CANCELLED` (31,6) with a name (which player the message is about) and a reason byte from `TradeError`.

### Lines 43–44 — `answers_to`

```python
def answers_to(player: Player, key: str) -> bool:
    return key in (name_key(player.name), name_key(player.display_name))
```

- True if `key` matches the player's real base name or their display name (nickname). Lets a request typed as the shown nickname still find the mouse.

### Lines 47–51 — `find_in_room`

```python
def find_in_room(player: Player, name: str) -> Optional[Player]:
    if not player.room:
        return None
    key = name_key(name)
    return next((other for other in player.room.players if answers_to(other, key)), None)
```

- Looks only inside the player's current room. `next(..., None)` returns the first match or `None`.

### Lines 54–58 — `start_trade`

```python
def start_trade(player: Player, target: Player) -> None:
    trade = Trade([target, player])
    player.trade = target.trade = trade
    for trader in trade.players:
        trader.send(Packet(Outgoing.TRADE_STARTED).int(trade.partner(trader).id))
```

- Creates the shared `Trade`, sets it on both players, and tells each client the *partner's* player id with `TRADE_STARTED` (31,7) so the window can show who is on the other side.

### Lines 61–65 — `request_trade` — target lookup

```python
def request_trade(player: Player, name: str) -> None:
    target = find_in_room(player, name)
    if not target:
        online = player.world.find_player(name)
        return trade_error(player, name, TradeError.OTHER_ROOM if online else TradeError.OFFLINE)
```

- First search the room. If not there, check whether the name is online anywhere: online → `OTHER_ROOM`, else `OFFLINE`. The `return trade_error(...)` style just sends the error and exits (the function returns `None` either way).

### Lines 66–73 — `request_trade` — refusals

```python
    if target is player:
        return
    if player.is_guest or target.is_guest:
        return trade_error(player, target.display_name, TradeError.INTERNAL)
    if target.is_shaman:
        return trade_error(player, target.display_name, TradeError.SHAMAN)
    if player.trade or target.trade:
        return trade_error(player, target.display_name, TradeError.BUSY)
```

- Trading with yourself is silently ignored.
- Guests have no saved bag, so any trade with a guest is refused with `INTERNAL`.
- The target may not be the shaman (the requester can be).
- Either side already trading → `BUSY`.

### Lines 74–80 — `request_trade` — pending requests

```python
    requests = player.world.trade_requests
    if requests.get(target.id) == player.id:
        del requests[target.id]
        requests.pop(player.id, None)
        return start_trade(player, target)
    requests[player.id] = target.id
    target.send(Packet(Outgoing.TRADE_INVITE).int(player.id))
```

- If the target already asked *us* (`requests[target.id] == player.id`), this is the answer: remove both pending requests and open the trade.
- Otherwise remember our request (overwriting any older one of ours — one pending request per requester) and send the target `TRADE_INVITE` (31,5) with our id.

### Lines 83–90 — `decline_trade`

```python
def decline_trade(player: Player, name: str, silent: bool) -> None:
    trade = player.trade
    if trade and answers_to(trade.partner(player), name_key(name)):
        return end_trade(player, TradeError.ENDED)
    requester = find_in_room(player, name) or player.world.find_player(name)
    if requester and player.world.trade_requests.get(requester.id) == player.id:
        del player.world.trade_requests[requester.id]
        trade_error(requester, player.display_name, TradeError.SHAMAN if silent else TradeError.DECLINED)
```

- Case 1: we are in a trade with the named player → end it with `ENDED` for both.
- Case 2: someone asked us to trade → find them (room first, then the whole server), and if their pending request really targets us, delete it and tell them.
- `silent` comes from the client. A silent decline is reported to the requester as `SHAMAN` (5), otherwise `DECLINED` (1). The code does not say why reason 5 was chosen for silent declines; the test only covers the non-silent path.

### Lines 93–99 — `end_trade`

```python
def end_trade(player: Player, reason: int) -> None:
    trade = player.trade
    if not trade:
        return
    for trader in trade.players:
        trader.trade = None
        trade_error(trader, player.display_name, reason)
```

- Clears `trade` on both players and sends both a `TRADE_CANCELLED` carrying the display name of the player who caused the end.
- Does nothing if there is no trade, so it is safe to call twice.

### Lines 102–107 — `forget`

```python
def forget(player: Player) -> None:
    end_trade(player, TradeError.ENDED)
    requests = player.world.trade_requests
    involved = [requester_id for requester_id, target_id in requests.items() if player.id in (requester_id, target_id)]
    for requester_id in involved:
        del requests[requester_id]
```

- Called by `Player.join_room` and `Player.on_disconnected`. Ends any running trade and removes every pending request where the player is requester or target.
- The ids are collected into a list first because you cannot delete from a dict while iterating it.

### Lines 110–114 — `send_ready`

```python
def send_ready(trade: Trade) -> None:
    for trader in trade.players:
        partner = trade.partner(trader)
        trader.send(Packet(Outgoing.TRADE_READY).byte(1).bool(trade.ready.get(trader.id, False)))
        trader.send(Packet(Outgoing.TRADE_READY).byte(0).bool(trade.ready.get(partner.id, False)))
```

- Sends each trader two `TRADE_READY` (31,9) packets: first byte `1` = "your own tick", then byte `0` = "your partner's tick", each followed by the boolean state.

### Lines 117–125 — `offer_change` — how many can move

```python
def offer_change(player: Player, partner: Player, offer: Dict[int, int], item_id: int, add: bool, bulk: bool) -> int:
    offered = offer.get(item_id, 0)
    step = BULK_STEP if bulk else 1
    if not add:
        return min(step, offered)
    if not offered and len(offer) >= MAX_TRADE_ITEMS:
        return 0
    room_left = CATALOG[item_id].max - partner.consumables.get(item_id, 0) - offered
    return min(step, player.consumables.get(item_id, 0) - offered, room_left)
```

- Pure calculation, no side effects. Returns the amount to add or remove (0 means "no change").
- Remove: at most `step`, and never more than currently offered.
- Add a new item when 5 different items are already offered → 0.
- `room_left`: how many more the *partner* can receive without passing the item's `max` (their current count plus what is already offered).
- Add: the smallest of `step`, what we still own beyond the offer, and `room_left`. Example: own 4, offered 0, bulk → `min(10, 4, ...)` = 4.

### Lines 128–135 — `change_offer` — validation

```python
def change_offer(player: Player, item_id: int, add: bool, bulk: bool) -> None:
    trade, item = player.trade, CATALOG.get(item_id)
    if not trade or not item or not item.tradable:
        return
    partner, offer = trade.partner(player), trade.offer(player)
    amount = offer_change(player, partner, offer, item_id, add, bulk)
    if amount <= 0:
        return
```

- Ignored when not trading, unknown item, or untradable (for example the untradable yellow fireworks, id 0).
- Computes the amount; non-positive means nothing to do.

### Lines 136–140 — `change_offer` — update the offer

```python
    offered = offer.get(item_id, 0) + (amount if add else -amount)
    if offered:
        offer[item_id] = offered
    else:
        offer.pop(item_id, None)
```

- New offered total. Zero removes the key so the 5-items limit counts only real entries.

### Lines 141–142 — `change_offer` — tell both clients

```python
    player.send(Packet(Outgoing.TRADE_ITEM).bool(True).short(item_id).bool(add).byte(amount).bool(False))
    partner.send(Packet(Outgoing.TRADE_ITEM).bool(False).short(item_id).bool(add).byte(amount).bool(False))
```

- `TRADE_ITEM` (31,8): first bool = "this is your own side" (True to the player, False to the partner), item id, add/remove flag, the amount as one byte (at most 10, so it fits), and a trailing `False` whose meaning is not documented here.

### Lines 143–145 — `change_offer` — reset ready

```python
    trade.ready.clear()
    for trader in trade.players:
        trader.send(Packet(Outgoing.TRADE_READY).byte(2).bool(False))
```

- Any change clears both ticks and sends `TRADE_READY` with byte `2` and `False`; value 2 is used for "reset both sides".

### Lines 148–155 — `set_ready`

```python
def set_ready(player: Player, ready: bool) -> None:
    trade = player.trade
    if not trade:
        return
    trade.ready[player.id] = ready
    if all(trade.ready.get(trader.id) for trader in trade.players):
        return complete(trade)
    send_ready(trade)
```

- Stores the tick. If every trader is ready, completes the trade; otherwise re-sends both ticks to both clients.

### Lines 158–163 — `offers_valid`

```python
def offers_valid(transfers: List[Transfer]) -> bool:
    return all(
        giver.consumables.get(item_id, 0) >= amount and CATALOG[item_id].tradable
        for giver, _, offer in transfers
        for item_id, amount in offer.items()
    )
```

- Final check: every giver still owns at least the offered amount, and every item is still tradable. Needed because the bag can change between offering and accepting (for example a letter gift, which does not check `player.trade`).

### Lines 166–172 — `counts_after`

```python
def counts_after(trade: Trade, transfers: List[Transfer]) -> Dict[int, Dict[int, int]]:
    counts = {trader.id: dict(trader.consumables) for trader in trade.players}
    for giver, taker, offer in transfers:
        for item_id, amount in offer.items():
            counts[giver.id][item_id] = counts[giver.id].get(item_id, 0) - amount
            counts[taker.id][item_id] = counts[taker.id].get(item_id, 0) + amount
    return counts
```

- Simulates the swap on *copies* of both bags (`dict(...)`) and returns the result per player id. Nothing real changes yet.

### Lines 175–176 — `exceeds_max`

```python
def exceeds_max(counts: Dict[int, Dict[int, int]]) -> bool:
    return any(quantity > CATALOG[item_id].max for bag in counts.values() for item_id, quantity in bag.items())
```

- True if any resulting count is above the item's `max`. Note it checks every item in both bags, not only the traded ones.

### Lines 179–184 — `complete` — check first

```python
def complete(trade: Trade) -> None:
    first, second = trade.players
    transfers = [(first, second, trade.offer(first)), (second, first, trade.offer(second))]
    counts = counts_after(trade, transfers)
    if not offers_valid(transfers) or exceeds_max(counts):
        return end_trade(first, TradeError.INTERNAL)
```

- Builds both transfers, simulates them, and if anything is wrong cancels the trade for both with `INTERNAL`.

### Lines 185–191 — `complete` — commit

```python
    for trader in trade.players:
        trader.trade = None
        trader.consumables = {item_id: quantity for item_id, quantity in counts[trader.id].items() if quantity > 0}
        trader.quickbar = [item_id for item_id in trader.quickbar if item_id in trader.consumables]
        save(trader)
        trader.send(Packet(Outgoing.TRADE_DONE))
        send_inventory(trader)
```

- For each trader: leave the trade, replace the bag with the simulated one (dropping zero counts), drop quick-bar items they no longer own, save to the database, send `TRADE_DONE` (31,10) and the full new inventory.

## How it behaves at runtime

```mermaid
sequenceDiagram
    participant A as Mouse
    participant S as Server (trade.py)
    participant B as Friend
    A->>S: 31,5 TRADE_REQUEST "Friend#1234"
    S->>B: 31,5 TRADE_INVITE id(A)
    B->>S: 31,5 TRADE_REQUEST "Mouse#1234"
    S->>A: 31,7 TRADE_STARTED id(B)
    S->>B: 31,7 TRADE_STARTED id(A)
    A->>S: 31,8 change item 23, add, bulk
    S->>A: 31,8 mine, 23, add, 4
    S->>B: 31,8 theirs, 23, add, 4
    S->>A: 31,9 reset (2, false)
    S->>B: 31,9 reset (2, false)
    A->>S: 31,9 ready
    S->>A: 31,9 (1,true) (0,false)
    S->>B: 31,9 (1,false) (0,true)
    B->>S: 31,9 ready
    S->>S: counts_after, offers_valid, exceeds_max
    S->>A: 31,10 TRADE_DONE + 31,1 inventory
    S->>B: 31,10 TRADE_DONE + 31,1 inventory
```

This is exactly what `tests/test_inventory.py::test_trade` drives with two fake clients.

## Gotchas

- The two saves in `complete` are separate database writes. A crash between them could leave one side saved and the other not.
- A request is keyed by the requester, so a second request from the same player silently replaces the first.
- Only the *target* may not be the shaman; a shaman can still start the request.
- `find_player` (fallback lookup) matches real names only, while `find_in_room` also matches FunCorp nicknames.
- `TRADE_ITEM` sends the amount as a single byte (`Packet.byte` packs 0–255, and a signed reader on the client side would see values above 127 as negative). Keep `BULK_STEP` small.
- `exceeds_max` checks every item in both bags. A bag already above `max` (for example after an admin edit) makes every trade fail with `INTERNAL`.
- `TradeError.DONE` exists but is never sent.
