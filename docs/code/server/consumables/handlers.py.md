# server/consumables/handlers.py

**What this file does.** It is the packet-facing side of the consumables feature. It registers handlers for opening the bag (`31,1`), pinning items to the quick bar (`31,4`), **using** an item (`31,3`), painting with a paintbrush (`100,40`), sending a letter with gifts (`28,15`) and the four trade packets (`31,5`, `31,6`, `31,8`, `31,9`). Most of the file is the table of "what each kind of item does when used": coins add currency, fireworks play an animation, throwables summon an object, costumes and pets last for a while, chests roll a random reward, and so on.

## Where it fits

| Direction | File | What it uses |
|---|---|---|
| imported by | `server/app.py` | the module name `'server.consumables.handlers'` is in the handler list, so importing it runs every `@handles(...)` decorator |
| tested by | `tests/test_inventory.py` | bag, coins, throwables, costume/pet/selfie/emotes, paintbrush/wallpaper/counters, chests/present/balloon, letters, trades |
| depends on | `server/consumables/items.py` | catalog, item-id constants, `give`, `set_quantity`, `set_equipped`, `send_inventory`, `pet_packet`, `save_timed`, `notify_received` |
| depends on | `server/consumables/trade.py` | `request_trade`, `decline_trade`, `change_offer`, `set_ready` |
| depends on | `server/game/gameplay.py` | `kill` (the tombstone kills its user) |
| depends on | `server/game/messages.py` | `send_translated` (error message for letters) |
| depends on | `server/net/dispatch.py` | `@handles(code)` registration |
| depends on | `server/progression/rewards.py`, `server/progression/rules.py` | titles and badges a player owns; announcing new ones |
| depends on | `server/shop/catalog.py` | `clothing_id` (turns `[category, index]` into a clothing id) |

```mermaid
flowchart LR
    client((Client)) --> dispatch[net/dispatch.py]
    app[app.py] -->|imports| handlers[consumables/handlers.py]
    dispatch -->|31,1 31,3 31,4 100,40 28,15| handlers
    dispatch -->|31,5 31,6 31,8 31,9| handlers
    handlers --> items[consumables/items.py]
    handlers --> trade[consumables/trade.py]
    handlers --> gameplay[game/gameplay.py kill]
    handlers --> rewards[progression/rewards.py]
```

## Key ideas

| Term | Meaning |
|---|---|
| `@handles(code)` | Decorator from `server/net/dispatch.py`. It stores the function in a routing table keyed by the `(category, code)` of an incoming packet. The function receives `(player, packet)`. |
| `PacketReader` | Reads fields from an incoming packet in order: `.byte()`, `.bool()`, `.short()` (2 bytes), `.int()` (4 bytes), `.utf()` (2-byte length + UTF-8 text), `.varint()`, `.rest()` (all remaining bytes). |
| varint | A variable-length integer: small numbers take 1 byte, larger ones more. This project uses signed **LEB128** (7 bits of value per byte, top bit = "more bytes follow"). |
| Dispatch table | `USES` maps an item *kind* to the function that runs when such an item is used. Adding a kind = adding one entry. |
| Return `False` | A use function returns `False` to say "do not consume the item" (nothing happened, or the item is permanent like a wallpaper). Returning `None` or `True` consumes one. |
| Shaman summon | The packet that makes an object appear in the map (normally the shaman's planks, balloons...). Thrown consumables reuse it. |
| Cheese / fraise | The two currencies. Cheese is earned by playing; fraises (strawberries) are the premium currency. |
| Badge / title | Collectible profile rewards. Titles are text shown under the name; badges are small icons. |
| `itertools.count` | An endless counter: `next(counter)` returns 10000000, 10000001, ... |

## Walkthrough

### Lines 1–2 — Module docstring

```python
"""Inventory bag (31,1-4), what each consumable does when used, letters (28,15), paintbrushes (100,40) and trades
(31,5-9)."""
```

- Lists every packet family this module answers.

### Line 4 — Postponed annotations

```python
from __future__ import annotations
```

- Type hints are stored as strings, so `Player` can be named without a runtime import.

### Lines 6–9 — Standard library imports

```python
import itertools
import random
import time
from typing import TYPE_CHECKING, Dict, Optional, Set, Tuple
```

- `itertools` for object ids, `random` for chests/presents/balloons, `time` for costume and pet expiry; typing helpers.

### Lines 11–39 — Imports from the bag module

```python
from server.consumables.items import (
    CAMPFIRE,
    CAMPFIRE_OBJECT,
    CATALOG,
    CHEESE_COIN,
    CHEESE_COUNTER,
    CHEST_FALLBACK_TICKETS,
    COSTUME_SECONDS,
    EFFECTS,
    EMOTES,
    FISH,
    FRAISE_COIN,
    GOLDEN_TICKET,
    HOT_AIR_BALLOON,
    LETTERS,
    PET_SECONDS,
    PLAYTIME_COUNTER,
    PRESENT,
    SEASHELL,
    THROWN_OBJECTS,
    TOMBSTONE,
    give,
    notify_received,
    pet_packet,
    save_timed,
    send_inventory,
    set_equipped,
    set_quantity,
)
```

- Every constant and helper from `server/consumables/items.py` that the use functions need (see that doc for their values).

### Lines 40–48 — Other project imports

```python
from server.consumables.trade import change_offer, decline_trade, request_trade, set_ready
from server.game.gameplay import kill
from server.game.messages import send_translated
from server.net.dispatch import handles
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import Packet, PacketReader
from server.progression.rewards import account_titles, announce_badge, announce_titles
from server.progression.rules import stat_badges
from server.shop.catalog import clothing_id
```

- Trade functions; `kill` for the tombstone; `send_translated` for a localized error; the dispatch decorator; packet codes and classes; progression helpers that list and announce titles and badges; `clothing_id` to convert chest clothing rewards to shop ids.

### Lines 50–51 — Type-only import

```python
if TYPE_CHECKING:
    from server.game.player import Player
```

- `Player` only for type hints.

### Lines 53–55 — Throw physics and paint ink

```python
THROW_OFFSET_X = 28
THROW_SPEED_X, THROW_SPEED_Y = 10, -3
PAINT_INK = 2000
```

- `THROW_OFFSET_X = 28`: thrown objects appear 28 pixels in front of the mouse.
- `THROW_SPEED_X, THROW_SPEED_Y = 10, -3`: initial speed (sideways, and slightly upward since negative y is up). Sent multiplied by 100.
- `PAINT_INK = 2000`: amount of ink the client gets when a paintbrush is used.

### Lines 56–57 — Sub-actions of the paint packet (100,40)

```python
PAINT_START, PAINT_SEGMENT, PAINT_CLEAR, SHOW_CHEESE, SHOW_PLAYTIME = 1, 2, 3, 4, 5
SEGMENT_COORDINATES = 4
```

- The same packet code carries several actions, chosen by its first byte: 1 start painting, 2 one line segment, 3 clear drawings, 4 show the cheese counter, 5 show the playtime counter.
- `SEGMENT_COORDINATES = 4`: a segment has four ints (start x, start y, end x, end y).

### Lines 58–60 — Selfie, present rewards, items usable when not playing

```python
SELFIE_EMOTE = 12
PRESENT_REWARDS = ((CHEESE_COIN, 1, 2), (GOLDEN_TICKET, 1, 1), (SEASHELL, 1, 6))
USABLE_OUTSIDE_PLAY = ('coin', 'chest', 'wallpaper')
```

- `SELFIE_EMOTE = 12`: the selfie item plays emote 12.
- `PRESENT_REWARDS`: `(item, min, max)` choices for a present: 1–2 cheese coins, 1 golden ticket, or 1–6 seashells.
- `USABLE_OUTSIDE_PLAY`: coins, chests and wallpapers may be used while dead or after finishing the round; everything else needs a mouse that is alive in the round.

### Lines 61–63 — Object id counter and reward type

```python
_object_ids = itertools.count(10_000_000)

ChestReward = Tuple[str, int]
```

- `_object_ids` gives every summoned object a unique id. Starting at 10,000,000 keeps them far from the ids the client assigns to normal shaman objects (presumably the reason; the code does not say).
- `ChestReward` is a `(kind, value)` tuple like `('title', 128)` or `('clothing', 189)`.

### Lines 66–68 — Handler: open the bag (31,1)

```python
@handles(Incoming.OPEN_INVENTORY)
def on_open_inventory(player: Player, packet: PacketReader) -> None:
    send_inventory(player)
```

- The client asks for the inventory; the server sends the full list.

### Lines 71–73 — Handler: equip / unequip on the quick bar (31,4)

```python
@handles(Incoming.EQUIP_CONSUMABLE)
def on_equip(player: Player, packet: PacketReader) -> None:
    set_equipped(player, packet.short(), packet.bool())
```

- Reads the item id (short) and a boolean "equipped", in that order. Python evaluates call arguments left to right, so the reads happen in wire order.

### Lines 76–81 — Handler: use an item (31,3) — guard checks

```python
@handles(Incoming.USE_CONSUMABLE)
def on_use(player: Player, packet: PacketReader) -> None:
    item_id = packet.short()
    item = CATALOG.get(item_id)
    if not item or not item.usable or not player.consumables.get(item_id) or not player.room or player.trade:
        return
```

- Reads the item id. Refuses silently if: unknown item, not usable, not owned, the player is not in a room, or a trade is open (so you cannot use an item you just offered).

### Lines 82–83 — Use: must be playing

```python
    if item.kind not in USABLE_OUTSIDE_PLAY and not player.is_playing:
        return
```

- Except for coins, chests and wallpapers, the mouse must be alive and not finished (`player.is_playing`).

### Lines 84–86 — Use: run the kind's function, then consume

```python
    use_item = USES.get(item.kind)
    if use_item and use_item(player, item_id) is not False:
        set_quantity(player, item_id, player.consumables.get(item_id, 0) - 1)
```

- Looks up the function for the item's kind. `letter` has no entry (letters are spent by `on_send_letter`), so using one does nothing.
- If the function did not return `False`, one item is removed with `set_quantity`, which also saves and updates the client.

### Lines 89–91 — `give_and_notify`

```python
def give_and_notify(player: Player, item_id: int, amount: int) -> None:
    give(player, item_id, amount)
    notify_received(player, item_id, amount)
```

- Adds items and shows the "you received" popup. The popup shows the requested amount even if `give` clamped it to the item's max.

### Lines 94–103 — `use_coin`

```python
def use_coin(player: Player, item_id: int) -> bool:
    if item_id == CHEESE_COIN:
        player.inventory.cheese += 1
    elif item_id == FRAISE_COIN:
        player.inventory.strawberries += 1
    else:
        return False
    player.save_inventory()
    player.send(Packet(Outgoing.CURRENCY_RECEIVED).byte(int(item_id == FRAISE_COIN)).int(1))
    return True
```

- Cheese coin → +1 cheese; fraise coin → +1 fraise. Any other coin returns `False` (not consumed; in practice they are not usable anyway).
- `save_inventory()` writes the wallet to the database.
- `CURRENCY_RECEIVED` (8,50): first byte 0 = cheese, 1 = fraise (`int(True)` is 1), then the amount.

### Lines 106–107 — `use_effect`

```python
def use_effect(player: Player, item_id: int) -> None:
    player.room.broadcast(Packet(Outgoing.CONSUMABLE_USED).int(player.id).short(item_id))
```

- Broadcasts `CONSUMABLE_USED` (31,3) with the player id and item id; every client in the room plays the matching animation.

### Lines 110–125 — `spawn` — summon an object for everyone

```python
def spawn(
    player: Player, object_type: int, x: int, y: int, speed_x: int = 0, speed_y: int = 0, collidable: bool = True
) -> None:
    player.room.broadcast(
        Packet(Outgoing.SHAMAN_SUMMON)
        .int(next(_object_ids))
        .varint(object_type)
        .varint(x)
        .varint(y)
        .varint(0)
        .varint(speed_x * 100)
        .varint(speed_y * 100)
        .bool(False)
        .byte(int(collidable))
        .byte(0)
    )
```

- Broadcasts `SHAMAN_SUMMON` (5,20): unique object id, object type, x, y (all varints), then `varint(0)` (angle), horizontal and vertical speed times 100, `bool(False)`, collidable as a byte, and a final `byte(0)`. The meaning of the last false/zero fields is not documented here.
- Positions are in pixels: `player.x`/`player.y` are kept up to date from movement packets in `server/game/gameplay.py`.

### Lines 128–138 — `throw`

```python
def throw(player: Player, item_id: int) -> None:
    object_type, collidable = THROWN_OBJECTS[item_id]
    direction = 1 if player.facing_right else -1
    in_front_x = player.x + direction * THROW_OFFSET_X
    if item_id == TOMBSTONE:
        spawn(player, object_type, player.x, player.y, collidable=collidable)
        kill(player, player.room, 0)
    elif item_id == FISH:
        spawn(player, object_type, in_front_x, player.y, collidable=collidable)
    else:
        spawn(player, object_type, in_front_x, player.y, direction * THROW_SPEED_X, THROW_SPEED_Y, collidable)
```

- Looks up the object type; `direction` is +1 or -1 depending on where the mouse faces.
- Tombstone: placed exactly on the mouse, then the mouse is killed (`kill(..., 0)`; 0 is the death type).
- Fish: placed in front of the mouse with no speed (dropped).
- Everything else: placed in front and thrown forward and slightly upward.

### Lines 141–142 — `emote`

```python
def emote(player: Player, emote_id: int) -> None:
    player.room.broadcast(Packet(Outgoing.PLAYER_EMOTE).int(player.id).byte(emote_id).bool(False))
```

- Broadcasts `PLAYER_EMOTE` (8,1): player id, emote number, and `False` (the emote is not forced to loop, as far as the code shows).

### Lines 145–148 — `use_costume`

```python
def use_costume(player: Player, item_id: int) -> None:
    player.timed['costume'] = [CATALOG[item_id].data['fur'], int(time.time()) + COSTUME_SECONDS]
    save_timed(player)
    player.room.respawn(player)
```

- Stores `[fur id, expiry time]` under `'costume'` for 20 minutes and saves it. `player.look_string()` replaces the fur with the costume while it is active.
- `room.respawn(player)` re-sends the mouse to everyone so the new look shows at once.

### Lines 151–154 — `use_pet`

```python
def use_pet(player: Player, item_id: int) -> None:
    player.timed['pet'] = [CATALOG[item_id].data['pet'], int(time.time()) + PET_SECONDS]
    save_timed(player)
    player.room.broadcast(pet_packet(player))
```

- Same idea for pets (1 hour), then broadcasts the pet packet built by `pet_packet`.

### Lines 157–159 — `use_paintbrush`

```python
def use_paintbrush(player: Player, item_id: int) -> None:
    player.paint_color = CATALOG[item_id].data['color']
    player.send(Packet(Outgoing.PAINT).byte(PAINT_START).short(PAINT_INK).int(player.paint_color))
```

- Remembers the brush colour on the player and sends `PAINT` with action 1 (start), the ink amount and the colour, which opens painting mode on that client only.

### Lines 162–164 — `use_wallpaper`

```python
def use_wallpaper(player: Player, item_id: int) -> bool:
    player.send(Packet(Outgoing.WALLPAPER).utf(CATALOG[item_id].data['wallpaper']))
    return False
```

- Sends `WALLPAPER` (144,47) with the wallpaper name (for example `"fishing"`). Returns `False`: wallpapers are never consumed.

### Lines 167–168 — `use_selfie`

```python
def use_selfie(player: Player, item_id: int) -> None:
    emote(player, SELFIE_EMOTE)
```

- Plays emote 12.

### Lines 171–176 — `owned_badges`

```python
def owned_badges(player: Player) -> Set[int]:
    account = player.world.accounts.get(player.name)
    stats = account.stats if account else {}
    rewards = account.rewards.get('badges', []) if account else []
    fur_badges = player.inventory.badges(player.world.catalog.fur_badges)
    return set(fur_badges) | set(stat_badges(stats)) | set(rewards)
```

- Union of three sources: badges the player gets from owned furs (`fur_badges.json`), badges earned by stats (`stat_badges`), and badges stored as rewards in the account. A guest has no account, so only fur badges count.

### Lines 179–182 — `chest_reward_pool` — which reward lists apply

```python
def chest_reward_pool(player: Player, chest_id: int) -> Set[ChestReward]:
    reward_lists = [CATALOG[chest_id].data.get('rewards', {})]
    if not any(reward_lists[0].values()):
        reward_lists = [item.data['rewards'] for item in CATALOG.values() if item.data.get('rewards')]
```

- Starts with the chest's own `rewards`. If all its lists are empty (for example the "Global event chest"), it uses the reward lists of *every* chest in the catalog instead.

### Lines 183–191 — `chest_reward_pool` — remove what the player already has

```python
    titles = account_titles(player.world.accounts.get(player.name), player.roles)
    badges = owned_badges(player)
    pool = set()
    for rewards in reward_lists:
        pool |= {('title', title) for title in rewards['titles'] if title not in titles}
        pool |= {('badge', badge) for badge in rewards['badges'] if badge not in badges}
        reward_clothing = (clothing_id(category, index) for category, index in rewards['clothing'])
        pool |= {('clothing', item_id) for item_id in reward_clothing if item_id not in player.inventory.clothing}
    return pool
```

- Builds a set of `(kind, value)` rewards the player does **not** own yet: titles not already unlocked, badges not owned, clothing not in the wardrobe. Chest clothing is stored as `[category, index]` and converted with `clothing_id`.

### Lines 194–200 — `use_chest` — guards and fallback

```python
def use_chest(player: Player, item_id: int) -> bool:
    if player.is_guest:
        return False
    pool = chest_reward_pool(player, item_id)
    if not pool:
        give_and_notify(player, GOLDEN_TICKET, CHEST_FALLBACK_TICKETS)
        return True
```

- Guests cannot open chests (not consumed).
- If nothing new is left, the player gets 40 golden tickets instead.

### Lines 201–206 — `use_chest` — clothing reward

```python
    kind, value = random.choice(sorted(pool))
    if kind == 'clothing':
        player.inventory.clothing[value] = None
        player.save_inventory()
        player.room.broadcast(Packet(Outgoing.SHOWCASE_ITEM).int(player.id).byte(0).int(value))
        return True
```

- `random.choice(sorted(pool))`: sorting makes the pick reproducible when the random generator is seeded (tests), since set order is not stable.
- Clothing is added to the wardrobe (`dict` key with value `None` = no custom colours), saved, and shown to the room with `SHOWCASE_ITEM` (8,44).

### Lines 207–212 — `use_chest` — title or badge reward

```python
    player.world.accounts.add_reward(player.name, kind + 's', value)
    if kind == 'title':
        announce_titles(player, {}, {value: 1})
    else:
        announce_badge(player, value)
    return True
```

- Stores the reward in the account under `'titles'` or `'badges'` (`kind + 's'`), then announces it (title popup or badge popup).

### Lines 215–220 — `show_badge_balloon` (hot air balloon)

```python
def show_badge_balloon(player: Player) -> bool:
    badges = sorted(owned_badges(player))
    if not badges:
        return False
    player.room.broadcast(Packet(Outgoing.BADGE_BALLOON).int(player.id).short(random.choice(badges)))
    return True
```

- Shows a random owned badge in a balloon over the mouse. With no badges it returns `False` and the balloon is not consumed.

### Lines 223–225 — `show_playtime`

```python
def show_playtime(player: Player) -> None:
    hours = (player.playtime + player.session_seconds()) // 3600
    player.room.broadcast(Packet(Outgoing.PAINT).byte(SHOW_PLAYTIME).int(player.id).short(hours // 24).byte(hours % 24))
```

- Total hours played = saved playtime + current session, divided by 3600. Broadcasts `PAINT` action 5 with days (`hours // 24`) and remaining hours.

### Lines 228–230 — `open_present`

```python
def open_present(player: Player) -> None:
    reward, low, high = random.choice(PRESENT_REWARDS)
    give_and_notify(player, reward, random.randint(low, high))
```

- Picks one of the three reward types and a random amount within its range.

### Lines 233–248 — `use_misc`

```python
def use_misc(player: Player, item_id: int) -> bool:
    if item_id in EFFECTS:
        use_effect(player, item_id)
    elif item_id in EMOTES:
        emote(player, EMOTES[item_id])
    elif item_id == CAMPFIRE:
        spawn(player, CAMPFIRE_OBJECT, player.x, player.y)
    elif item_id == HOT_AIR_BALLOON:
        return show_badge_balloon(player)
    elif item_id == CHEESE_COUNTER:
        player.room.broadcast(Packet(Outgoing.PAINT).byte(SHOW_CHEESE).int(player.id).int(player.inventory.cheese))
    elif item_id == PLAYTIME_COUNTER:
        show_playtime(player)
    elif item_id == PRESENT:
        open_present(player)
    return True
```

- One `if/elif` chain for the special "misc" items: visual effects, emotes, campfire (summons object 86 under the mouse), balloon, cheese counter (`PAINT` action 4 with the current cheese), playtime counter, present.
- Returns `True` at the end, so misc items without a branch (Fortune cookie) are still consumed. Only the balloon can return `False`.

### Lines 251–263 — `USES` dispatch table

```python
USES = {
    'coin': use_coin,
    'firework': use_effect,
    'tag': use_effect,
    'throwable': throw,
    'costume': use_costume,
    'pet': use_pet,
    'paintbrush': use_paintbrush,
    'wallpaper': use_wallpaper,
    'selfie': use_selfie,
    'chest': use_chest,
    'misc': use_misc,
}
```

- Kind → function. `firework` and `tag` both just play the effect. `letter` is intentionally absent.

### Lines 266–270 — Handler: paint (100,40) — guards

```python
@handles(Incoming.PAINT)
def on_paint(player: Player, packet: PacketReader) -> None:
    action, room = packet.byte(), player.room
    if not room or player.paint_color is None:
        return
```

- Reads the action byte. Ignored if the player is not in a room or never used a paintbrush (`paint_color is None`).

### Lines 271–275 — Paint: forward a line segment

```python
    if action == PAINT_SEGMENT:
        segment = Packet(Outgoing.PAINT).byte(PAINT_SEGMENT).int(player.id).int(player.paint_color)
        for _ in range(SEGMENT_COORDINATES):
            segment.int(packet.int())
        room.broadcast(segment, except_player=player)
```

- Copies the four coordinate ints from the client into a new packet with the painter id and colour, and sends it to everyone else (the painter already drew it locally).

### Lines 276–277 — Paint: clear

```python
    elif action == PAINT_CLEAR and packet.utf().lower() in (player.name.lower(), player.display_name.lower()):
        room.broadcast(Packet(Outgoing.PAINT).byte(PAINT_CLEAR).utf(player.display_name))
```

- The client sends a name; only if it is the player's own (real or display name, case-insensitive) does the server broadcast "clear the drawings of <display name>". You cannot clear someone else's drawing.

### Lines 280–286 — `read_gifts`

```python
def read_gifts(packet: PacketReader) -> Dict[int, int]:
    gifts: Dict[int, int] = {}
    for _ in range(packet.byte()):
        item_id, amount = packet.int(), packet.short()
        if amount > 0:
            gifts[item_id] = gifts.get(item_id, 0) + amount
    return gifts
```

- Reads a count byte, then that many `(int item_id, short amount)` pairs. Non-positive amounts are dropped; repeated ids are summed.

### Lines 289–295 — `can_send_gifts`

```python
def can_send_gifts(player: Player, letter_id: int, gifts: Dict[int, int]) -> bool:
    owned = dict(player.consumables)
    owned[letter_id] -= 1
    return all(
        item_id in CATALOG and CATALOG[item_id].tradable and owned.get(item_id, 0) >= amount
        for item_id, amount in gifts.items()
    )
```

- Works on a copy of the bag with the letter already subtracted, so the letter itself cannot also be sent as a gift when you have only one.
- Every gift must exist in the catalog, be tradable and be owned in sufficient quantity.

### Lines 298–301 — `owned_letter_id`

```python
def owned_letter_id(player: Player, paper: int) -> Optional[int]:
    if not 0 <= paper < len(LETTERS) or player.is_guest or not player.consumables.get(LETTERS[paper]):
        return None
    return LETTERS[paper]
```

- Converts the paper index to a letter item id. Refuses out-of-range indexes, guests, and letters the player does not own.

### Lines 304–311 — Handler: send a letter (28,15) — read and check

```python
@handles(Incoming.SEND_LETTER)
def on_send_letter(player: Player, packet: PacketReader) -> None:
    name, paper = packet.utf(), packet.byte()
    gifts = read_gifts(packet)
    strokes = packet.rest()
    letter_id = owned_letter_id(player, paper)
    if letter_id is None:
        return
```

- Reads, in order: target name, paper index, the gift list, then all remaining bytes (`strokes`, the drawing on the letter) which the server forwards untouched.

### Lines 312–316 — Letter: target and gifts

```python
    target = player.world.find_player(name)
    if not target or target.is_guest or target is player:
        return send_translated(player, 'erreur.tribulle2.joueurNonConnecte', name)
    if not can_send_gifts(player, letter_id, gifts):
        return
```

- The target must be online, registered and not the sender; otherwise the sender gets the translated "player not connected" message.
- Invalid gifts → silently ignored.

### Lines 317–323 — Letter: spend and deliver

```python
    set_quantity(player, letter_id, player.consumables[letter_id] - 1)
    letter = Packet(Outgoing.LETTER).utf(player.display_name).utf(player.look_string()).byte(paper).byte(len(gifts))
    for item_id, amount in gifts.items():
        set_quantity(player, item_id, player.consumables[item_id] - amount)
        give(target, item_id, amount)
        letter.int(item_id).short(amount)
    target.send(letter.raw(strokes))
```

- Removes one letter from the sender.
- Builds `LETTER` (28,15): sender display name, sender look, paper, gift count, then for each gift remove it from the sender, add it to the target with `give`, and append `(int id, short amount)`.
- Appends the original strokes and sends to the target only.

### Lines 326–328 — Handler: trade request (31,5)

```python
@handles(Incoming.TRADE_REQUEST)
def on_trade_request(player: Player, packet: PacketReader) -> None:
    request_trade(player, packet.utf())
```

- Reads the target name and delegates to `request_trade`.

### Lines 331–333 — Handler: trade decline (31,6)

```python
@handles(Incoming.TRADE_DECLINE)
def on_trade_decline(player: Player, packet: PacketReader) -> None:
    decline_trade(player, packet.utf(), packet.bool())
```

- Reads name and the "silent" flag.

### Lines 336–338 — Handler: change an offer (31,8)

```python
@handles(Incoming.TRADE_CHANGE_ITEM)
def on_trade_change_item(player: Player, packet: PacketReader) -> None:
    change_offer(player, packet.short(), packet.bool(), packet.bool())
```

- Reads item id, add/remove, bulk.

### Lines 341–343 — Handler: ready (31,9)

```python
@handles(Incoming.TRADE_READY)
def on_trade_ready(player: Player, packet: PacketReader) -> None:
    set_ready(player, packet.bool())
```

- Reads the ready flag.

## How it behaves at runtime

A player alive in a round presses the quick-bar key for a pufferfish (id 1):

1. Client sends `31,3` with short `1`.
2. `on_use` checks: item exists and is usable, player owns one, is in a room, is not trading, and is playing.
3. `USES['throwable']` is `throw`; the pufferfish maps to object type 65, collidable.
4. `spawn` broadcasts `5,20` to the room: new id 10000000+, type 65, 28 px in front, speed (±1000, -300).
5. `throw` returned `None` (not `False`), so `set_quantity` lowers the count, saves the bag and sends `31,2` (or the full bag if it was the last one).

```mermaid
sequenceDiagram
    participant C as Client
    participant H as handlers.py
    participant I as items.py
    participant R as Room (all clients)
    C->>H: 31,3 USE_CONSUMABLE id=1
    H->>H: guards + USES['throwable']
    H->>R: 5,20 SHAMAN_SUMMON type 65
    H->>I: set_quantity(player, 1, n-1)
    I->>C: 31,2 CONSUMABLE_COUNT
```

## Gotchas

- Return value contract: only an explicit `False` keeps the item. Returning `None` by accident consumes it.
- `paint_color` is never reset. After one paintbrush, the player can keep sending segments for the rest of the connection.
- Letters do not check `player.trade`; the trade code re-validates bags at completion for that reason.
- Letter gifts given to a receiver already near `max` are clamped by `give`: the sender loses the full amount, the receiver gets less.
- `spawn` writes positions and speeds as varints while most other packets here use fixed-size shorts/ints; the client reads by position, so keep each layout exactly as it is.
- Chest picks avoid duplicates, but once a player owns everything, every chest becomes 40 golden tickets (capped at the ticket max of 500).
- The "Global event chest" (2473) has empty reward lists in the JSON (the wiki gives none), so it draws from every chest's rewards.
