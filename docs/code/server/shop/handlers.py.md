# server/shop/handlers.py

**What this file does.** This module is the network side of the shop. It registers the packet handlers for everything a player does in the shop window (open it, buy clothing or a shaman skin or a banner, wear/remove, unlock and set colours, equip a skin or a banner) and it holds the functions that *write* shop packets: the big "whole shop" packet, the outfit preview, the equipped shaman skins, the fur preload list, and sale promotions. The rules themselves (paying, toggling) live in `server/shop/inventory.py`; prices and ids in `server/shop/catalog.py`; Fashion Squad sales in `server/fashion/store.py`.

## Where it fits

| Direction | File | What it uses |
|---|---|---|
| Depends on | `server/net/dispatch.py` | `@handles(code, saves_inventory=True)` registers each handler |
| Depends on | `server/net/opcodes.py` | `Incoming.*` / `Outgoing.*` packet codes |
| Depends on | `server/net/protocol.py` | `Packet` (writer) and `PacketReader` (reader) |
| Depends on | `server/shop/catalog.py`, `server/shop/inventory.py` | catalog data and inventory rules |
| Depends on | `server/fashion/store.py` | `LIVE`, `PAST`, `Sale`, `discounted` |
| Depends on | `server/consumables/items.py` | `save_timed` (dropping a costume) |
| Imported by | `server/app.py` | listed as `'server.shop.handlers'` so the `@handles` decorators run |
| Imported by | `server/accounts/login.py` | `send_fur_preload`, `send_promotions` at login |
| Imported by | `server/fashion/handlers.py` | `discounted_fraise_price`, `pay`, `promotion`, `send_look`, `send_shop` |
| Tested by | `tests/test_server.py`, `tests/test_fashion.py`, `tests/test_gift_codes.py`, `tests/test_login_rules.py` | real server + fake clients exchanging these packets |

```mermaid
flowchart LR
    client((client)) -- "(20,19) buy" --> player[game/player.py<br/>Player.handle]
    player -- ROUTES lookup --> h[shop/handlers.py]
    h --> inv[shop/inventory.py]
    h --> cat[World.catalog]
    h --> fashion[World.fashion<br/>sales, outfits]
    h -- Packet --> client
    player -- saves_inventory --> db[(accounts.db)]
```

## Key ideas

| Term | Meaning |
|---|---|
| Packet code | Every packet starts with two bytes `(category, code)`, e.g. `(20, 19)` = buy clothing. `Incoming` is client -> server, `Outgoing` server -> client (`server/net/opcodes.py`). |
| `Packet` | Builder for an outgoing packet. Each method appends one value and returns the packet, so calls can be chained: `Packet(code).int(1).utf('x')`. |
| `PacketReader` | Reads values from an incoming payload in order (`.int()`, `.short()`...). Reading past the end of a too-short payload raises (`struct.error` or `IndexError`), and the error is caught and logged by `Player.handle`. |
| Field types | `byte` = 1 byte, `bool` = 1 byte 0/1, `short` = 2 bytes, `int` = 4 bytes (big-endian), `utf` = 2-byte length + UTF-8 text, `varint` = variable length integer. |
| varint / LEB128 | A compact integer encoding: 7 bits per byte, the top bit says "more bytes follow". Small numbers take 1 byte. This server uses the signed variant (`encode_varint` in `server/net/protocol.py`). |
| `@handles(code, saves_inventory=True)` | Registers the function in `ROUTES`; after it runs without raising, `Player.handle` calls `player.save_inventory()`, which writes the inventory to the database. |
| `TYPE_CHECKING` | `typing.TYPE_CHECKING` is `False` at runtime; imports under it exist only for type checkers. Used to avoid a circular import with `server/game/player.py`. |
| Shaman | The player who places objects for the others; shaman skins are cosmetic variants of those objects. |
| Fraise | Strawberries, the premium currency. Fashion Squad sales discount only the fraise price. |
| Promotion | The "sale" ribbon the client shows on a discounted shop item. |

## Walkthrough

### Lines 1–1 — module docstring
```python
"""Shop packets: catalog and wardrobe sync, buying, equipping, colours, shaman skins, banners."""
```
- Summarises the packets handled here.

### Lines 3–21 — imports
```python
from __future__ import annotations

import time
from typing import TYPE_CHECKING, Dict, List

from server.consumables.items import save_timed
from server.fashion.store import LIVE, PAST, Sale, discounted
from server.net.dispatch import handles
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import Packet, PacketReader
from server.shop.catalog import (
    BANNER_PRICE,
    CODE_ONLY_CLOTHING,
    FUR_CATEGORY,
    HIDDEN_UNLESS_OWNED,
    Catalog,
    split_clothing_id,
)
from server.shop.inventory import DEFAULT_FUR_COLOR, Colors, Inventory
```
- `time` for comparing sale end times with now.
- `TYPE_CHECKING, Dict, List`: hints and the circular-import guard.
- `save_timed` persists `player.timed` (timed consumable effects) when a costume is dropped.
- From the fashion store: sale statuses and the shared discount rounding.
- Networking: `handles`, opcodes, `Packet` / `PacketReader`.
- From the catalog and inventory: constants, the `Catalog` type, id splitting, default fur colour, `Colors`, `Inventory`.

### Lines 23–26 — constant and type-only import
```python
ENDED_SALES_SENT_FOR = 7 * 24 * 3600

if TYPE_CHECKING:
    from server.game.player import Player
```
- `ENDED_SALES_SENT_FOR = 7 * 24 * 3600`: one week in seconds. Sales that ended less than a week ago are still sent so a client that saw the sale can remove its ribbon.
- `Player` is imported only for type checkers.

### Lines 29–34 — `write_owned_clothing`
```python
def write_owned_clothing(packet: Packet, clothing: Dict[int, Colors]) -> None:
    packet.varint(len(clothing))
    for item_id, colors in clothing.items():
        packet.varint(item_id).bool(False).varint(-1 if colors is None else len(colors))
        for color in colors or []:
            packet.varint(color)
```
- Appends the owned clothing list: count, then per item: id, a `False` flag (meaning unclear from this code; always false here), then the colour count, `-1` meaning "colours not unlocked" (`None`), followed by each colour. All as varints.

### Lines 37–42 — `write_clothing_catalog`
```python
def write_clothing_catalog(packet: Packet, catalog: Catalog) -> None:
    packet.int(len(catalog.clothing))
    for item_id, item in catalog.clothing.items():
        visibility = HIDDEN_UNLESS_OWNED if item_id in CODE_ONLY_CLOTHING else 0
        packet.short(item.category).short(item.index).byte(item.color_slots).bool(False).byte(visibility)
        packet.int(item.cheese_price).int(item.fraise_price).bool(False)
```
- Appends every clothing item on sale: count as `int`, then per item: category and index (`short`), number of colour slots (`byte`), a `False` flag, the visibility byte, cheese and fraise prices (`int`), and a final `False` flag.
- Visibility is `HIDDEN_UNLESS_OWNED` (10) for gift-code-only items, `0` otherwise, so code items are listed but hidden from players who do not own them.
- Prices here are the full prices; sale discounts are applied by the client from the promotion packets.

### Lines 45–51 — `write_owned_shaman_items`
```python
def write_owned_shaman_items(packet: Packet, inventory: Inventory) -> None:
    packet.short(len(inventory.shaman_items))
    for item_id, colors in inventory.shaman_items.items():
        packet.short(item_id).byte(int(item_id in inventory.equipped_shaman_items))
        packet.byte(0 if colors is None else len(colors) + 1)
        for color in colors or []:
            packet.int(color)
```
- Count (`short`), then per skin: id (`short`), equipped flag as a byte (`int(True) == 1`), then the colour field: `0` when colours were never set (`None`), otherwise `len(colors) + 1` followed by the colours as `int`s. The `+1` lets the client tell "no colours" apart from "an empty colour list".

### Lines 54–57 — `write_shaman_catalog`
```python
def write_shaman_catalog(packet: Packet, catalog: Catalog) -> None:
    packet.short(len(catalog.shaman))
    for item_id, item in catalog.shaman.items():
        packet.int(item_id).byte(item.color_slots).bool(False).byte(0).int(item.cheese_price).short(item.fraise_price)
```
- Count (`short`), then per skin: id (`int`), colour slots (`byte`), a `False` flag, a `0` byte, cheese price (`int`) and fraise price (`short`). The field layout follows what the client expects; the two constant fields are unexplained in the code.

### Lines 60–66 — `write_banners`
```python
def write_banners(packet: Packet, catalog: Catalog, inventory: Inventory) -> None:
    cheese_price, fraise_price = BANNER_PRICE
    packet.varint(len(catalog.banners))
    for banner in catalog.banners:
        packet.varint(banner).varint(cheese_price).varint(fraise_price).bool(False)
    write_varint_list(packet, inventory.banners)
    packet.varint(inventory.banner)
```
- Every banner has the same price (`BANNER_PRICE`).
- Writes the banners on sale (id, cheese price, fraise price, a `False` flag, all varints), then the player's owned banners as a varint list, then the banner currently shown (`0` = none).

### Lines 69–73 — `write_varint_list`
```python
def write_varint_list(packet: Packet, values: List[int]) -> Packet:
    packet.varint(len(values))
    for value in values:
        packet.varint(value)
    return packet
```
- Helper: length then values, all varints. Returns the packet so it can be used inline (as in `send_fur_preload`).

### Lines 76–91 — `send_shop`
```python
def send_shop(player: Player) -> None:
    """Whole shop state (client: InShopData)."""
    inventory, catalog = player.inventory, player.world.catalog
    packet = Packet(Outgoing.SHOP_DATA).int(inventory.cheese).int(inventory.strawberries).utf(inventory.look_string())
    write_owned_clothing(packet, inventory.clothing)
    write_clothing_catalog(packet, catalog)
    outfits = player.world.fashion.shop_outfits()
    packet.byte(len(outfits))
    for outfit in outfits:
        packet.short(outfit.id).utf(outfit.look).byte(outfit.background)
    packet.short(0)  # saved outfits
    write_owned_shaman_items(packet, inventory)
    write_shaman_catalog(packet, catalog)
    packet.varint(0).varint(0)  # emoji catalog, owned emojis
    write_banners(packet, catalog, inventory)
    player.send(packet)
```
- Sends the full shop state (client class `InShopData`). Called when the shop opens and after most purchases, because it is the simplest way to refresh everything.
- Line 79: shop cheese, strawberries (`int`s) and the player's look string.
- Lines 80–81: owned clothing, then the clothing catalog.
- Lines 82–85: the Fashion Squad ready-made outfits currently live: count as a `byte` (which is why `MAX_SHOP_OUTFITS` is 255 in `server/fashion/store.py`), then per outfit its id, look string and background.
- Line 86: saved outfits (player-made outfit slots) are not implemented, so count `0`.
- Lines 87–88: owned shaman skins, then the shaman catalog.
- Line 89: emojis are not implemented: empty catalog, no owned emojis.
- Line 90: banners. Line 91: send.

### Lines 94–103 — `send_look`
```python
def send_look(player: Player) -> None:
    """Current outfit (client: InShopLookPreview)."""
    inventory = player.inventory
    packet = Packet(Outgoing.SHOP_LOOK).short(inventory.fur)
    for category, index in enumerate(inventory.worn):
        colors = inventory.worn_colors(category, index) or []
        packet.int(index).byte(len(colors))
        for color in colors:
            packet.int(color)
    player.send(packet.int(DEFAULT_FUR_COLOR))
```
- Sends the outfit preview (client class `InShopLookPreview`) after wearing or recolouring something.
- Starts with the fur index (`short`), then for each of the 12 slots the worn index (`int`), the number of colours (`byte`) and the colours (`int`s).
- Ends with the fur colour, always the default brown.

### Lines 106–111 — `send_equipped_shaman_items`
```python
def send_equipped_shaman_items(player: Player) -> None:
    equipped = player.inventory.equipped_shaman_items
    packet = Packet(Outgoing.SHOP_EQUIPPED_SHAMAN_ITEMS).short(len(equipped))
    for item_id in equipped:
        packet.short(item_id)
    player.send(packet)
```
- Count (`short`) and ids (`short`) of the equipped shaman skins. Also used after buying clothing as a trick to make the client refresh its item grid (see `on_buy_clothing`).

### Lines 114–116 — `send_fur_preload`
```python
def send_fur_preload(player: Player) -> None:
    """Furs past the built-in ones are separate SWFs; shop grid icons stay blank unless they are preloaded."""
    player.send(write_varint_list(Packet(Outgoing.PRELOAD_FURS), player.world.catalog.downloadable_furs()))
```
- Sends the list of fur indexes above the built-in ones, so the client downloads them; without it the shop icons of those furs are blank. Called at login (`server/accounts/login.py`).

### Lines 119–120 — `discounted_fraise_price`
```python
def discounted_fraise_price(player: Player, clothing: bool, item_id: int, price: int) -> int:
    return discounted(price, player.world.fashion.discount(clothing, item_id))
```
- Applies the best live Fashion Squad sale for the item to a fraise price. `clothing` says which id space `item_id` is in (clothing ids and shaman ids can overlap, e.g. both have a `143`).

### Lines 123–132 — `promotion`
```python
def promotion(sale: Sale, active: bool) -> Packet:
    return (
        Packet(Outgoing.SHOP_PROMOTION)
        .bool(True)
        .bool(sale.clothing)
        .int(sale.item_id)
        .bool(active)
        .int(sale.ends)
        .byte(sale.percent)
    )
```
- Builds one sale ribbon packet: a leading `True` flag, whether it is clothing, the item id, whether the sale is active, its end time (Unix seconds, `int`) and the percentage (`byte`).
- Also used by `server/fashion/handlers.py` to broadcast a sale that was just added or removed.

### Lines 135–139 — `send_promotions`
```python
def send_promotions(player: Player) -> None:
    """Live sales, plus recently ended ones so the client drops their banner."""
    for sale in player.world.fashion.sales():
        if sale.status != PAST or sale.ends > time.time() - ENDED_SALES_SENT_FOR:
            player.send(promotion(sale, sale.status == LIVE))
```
- Called at login and when the shop opens.
- Sends every sale that is not past (live or scheduled), plus past sales that ended within the last week; past ones go out with `active=False` so the client drops the ribbon. Scheduled sales are also sent with `active=False`.

### Lines 142–147 — `pay`
```python
def pay(player: Player, use_strawberries: bool, cheese_price: int, fraise_price: int) -> bool:
    inventory = player.inventory
    if not inventory.pay(use_strawberries, cheese_price, fraise_price):
        return False
    player.send(Packet(Outgoing.SHOP_CURRENCY).int(inventory.cheese).int(inventory.strawberries))
    return True
```
- Wraps `Inventory.pay`; on success sends the new balances (`SHOP_CURRENCY`) so the wallet display updates. On failure, nothing is sent and nothing changes.

### Lines 150–155 — `announce_badge_unlocked`
```python
def announce_badge_unlocked(player: Player, badge: int) -> None:
    badge_packet = Packet(Outgoing.BADGE_UNLOCKED).int(player.id).short(badge)
    if player.room:
        player.room.broadcast(badge_packet)
    else:
        player.send(badge_packet)
```
- Tells clients that this player unlocked a badge (player id + badge id). Broadcast to the whole room when the player is in one, otherwise sent just to the player.

### Lines 158–161 — `on_open_shop`
```python
@handles(Incoming.OPEN_SHOP, saves_inventory=True)
def on_open_shop(player: Player, packet: PacketReader) -> None:
    send_promotions(player)
    send_shop(player)
```
- Opening the shop sends the sale ribbons first, then the whole shop.
- It is marked `saves_inventory=True` too, which simply saves the (unchanged) inventory.

### Lines 164–181 — `on_buy_clothing`
```python
@handles(Incoming.BUY_CLOTHING, saves_inventory=True)
def on_buy_clothing(player: Player, packet: PacketReader) -> None:
    item_id, use_strawberries = packet.int(), packet.byte() == 1
    item = player.world.catalog.sold_clothing(item_id)
    if not item or item_id in player.inventory.clothing:
        return
    fraise_price = discounted_fraise_price(player, True, item_id, item.fraise_price)
    if not pay(player, use_strawberries, item.cheese_price, fraise_price):
        return
    # Refresh first (it re-shows the grid but rebuilds the preview mouse), then mark owned:
    # ShopWindow.markItemOwned plays the "holding up the item" animation only for a not-yet-owned item.
    send_shop(player)
    player.inventory.clothing[item_id] = None
    player.send(Packet(Outgoing.SHOP_ITEM_OWNED).int(item_id).byte(0))
    badge = player.world.catalog.fur_badge(item)
    if badge:
        announce_badge_unlocked(player, badge)
    send_equipped_shaman_items(player)  # makes the client refresh the grid: "Buy" becomes "Wear"
```
- Reads the item id (`int`) and the currency flag (`byte`, `1` = strawberries).
- Line 167: `sold_clothing` returns `None` for unknown or gift-code-only items. Line 168 also ignores items already owned. Silent return: the client simply sees nothing happen.
- Line 170: the fraise price after any live sale; the cheese price is never discounted.
- Line 171: charge (and send the new balance); stop if it fails.
- Lines 173–177: order matters (comment): send the whole shop first, *then* mark the item owned and send `SHOP_ITEM_OWNED`, because the client plays the "holding up the item" animation only for an item it still thinks is not owned. The trailing `byte(0)` is part of that packet.
- Lines 178–180: buying a fur with a badge announces the badge.
- Line 181: the equipped-skins packet makes the client refresh the grid so the button changes from "Buy" to "Wear".
- After return, `Player.handle` saves the inventory.

### Lines 184–193 — `on_equip_clothing`
```python
@handles(Incoming.EQUIP_CLOTHING, saves_inventory=True)
def on_equip_clothing(player: Player, packet: PacketReader) -> None:
    item_id = packet.int()
    if item_id not in player.inventory.clothing:
        return
    player.inventory.toggle_clothing(item_id)
    category, _ = split_clothing_id(item_id)
    if category == FUR_CATEGORY and player.timed.pop('costume', None):
        save_timed(player)
    send_look(player)
```
- Reads the item id; ignores items the player does not own.
- Toggles it on or off (`Inventory.toggle_clothing`).
- If it was a fur and a timed costume (a consumable that replaces the fur) was active, removing it from `player.timed` lets the newly chosen fur show; `save_timed` stores that change.
- Sends the updated preview.

### Lines 196–201 — `on_set_clothing_colors`
```python
@handles(Incoming.SET_CLOTHING_COLORS, saves_inventory=True)
def on_set_clothing_colors(player: Player, packet: PacketReader) -> None:
    item_id, count = packet.int(), packet.byte()
    if player.inventory.clothing.get(item_id) is not None:
        player.inventory.clothing[item_id] = [packet.int() for _ in range(count)]
        send_look(player)
```
- Reads the item id and the colour count, then that many `int` colours.
- Only allowed when the item is owned *and* its colours are unlocked (`not None`). `.get` returns `None` both for "not owned" and "locked", so one check covers both. If refused, the colour ints are left unread, which is harmless.

### Lines 204–210 — `on_unlock_clothing_colors`
```python
@handles(Incoming.UNLOCK_CLOTHING_COLORS, saves_inventory=True)
def on_unlock_clothing_colors(player: Player, packet: PacketReader) -> None:
    item_id = packet.int()
    clothing = player.inventory.clothing
    if item_id in clothing and clothing[item_id] is None:
        clothing[item_id] = []  # colour customisation is free
        send_shop(player)
```
- Unlocks colour customisation for an owned item by changing `None` to `[]`. It costs nothing on this server (the comment says so). Then refreshes the shop.

### Lines 213–222 — `on_buy_shaman_item`
```python
@handles(Incoming.BUY_SHAMAN_ITEM, saves_inventory=True)
def on_buy_shaman_item(player: Player, packet: PacketReader) -> None:
    item_id, use_strawberries = packet.short(), packet.byte() == 1
    item = player.world.catalog.shaman.get(item_id)
    if not item or item_id in player.inventory.shaman_items:
        return
    fraise_price = discounted_fraise_price(player, False, item_id, item.fraise_price)
    if pay(player, use_strawberries, item.cheese_price, fraise_price):
        player.inventory.shaman_items[item_id] = None
        send_shop(player)
```
- Same idea as buying clothing, for shaman skins: id is read as a `short`, unknown or already-owned skins are ignored, the fraise price is discounted with `clothing=False`, and on payment the skin is added with colours `None` and the shop is resent.

### Lines 225–230 — `on_equip_shaman_item`
```python
@handles(Incoming.EQUIP_SHAMAN_ITEM, saves_inventory=True)
def on_equip_shaman_item(player: Player, packet: PacketReader) -> None:
    item_id = packet.int()
    if item_id in player.inventory.shaman_items:
        player.inventory.toggle_shaman_item(item_id, player.world.catalog.shaman)
        send_equipped_shaman_items(player)
```
- Note the id is read as an `int` here (the client sends different widths for buying and equipping).
- Owned skins are toggled (one skin per base object) and the equipped list is resent.

### Lines 233–238 — `on_set_shaman_item_colors`
```python
@handles(Incoming.SET_SHAMAN_ITEM_COLORS, saves_inventory=True)
def on_set_shaman_item_colors(player: Player, packet: PacketReader) -> None:
    item_id, count = packet.short(), packet.byte()
    if item_id in player.inventory.shaman_items:
        player.inventory.shaman_items[item_id] = [packet.int() for _ in range(count)]
        send_shop(player)
```
- Reads id (`short`), count (`byte`) and the colours; for an owned skin, replaces its colours and resends the shop. Unlike clothing, no "unlocked" step is needed.

### Lines 241–250 — `on_buy_banner`
```python
@handles(Incoming.BUY_BANNER, saves_inventory=True)
def on_buy_banner(player: Player, packet: PacketReader) -> None:
    banner, use_strawberries = packet.varint(), packet.varint() == 1
    if (
        banner in player.world.catalog.banners
        and banner not in player.inventory.banners
        and pay(player, use_strawberries, *BANNER_PRICE)
    ):
        player.inventory.banners.append(banner)
        send_shop(player)
```
- Reads banner id and currency flag as varints.
- The `and` chain runs left to right and stops at the first false part: the banner must be on sale, not owned yet, and only then is `pay` tried with the fixed `BANNER_PRICE` (unpacked into cheese and fraise prices). Banners are never discounted.
- On success, adds the banner and resends the shop.

### Lines 253–258 — `on_equip_banner`
```python
@handles(Incoming.EQUIP_BANNER, saves_inventory=True)
def on_equip_banner(player: Player, packet: PacketReader) -> None:
    banner = packet.varint()
    if banner in player.inventory.banners:
        player.inventory.toggle_banner(banner)
        send_shop(player)
```
- Reads the banner id; for an owned banner, shows it or hides it, then resends the shop.

## How it behaves at runtime

A player with 60 strawberries buys a fur that is 20% off:

```mermaid
sequenceDiagram
    participant C as Client
    participant P as Player.handle
    participant H as on_buy_clothing
    participant DB as accounts.db
    C->>P: (20,19) int 230218, byte 1
    P->>H: handler(player, reader)
    H->>H: sold_clothing(230218) -> item (fraise 50)
    H->>H: discount 20% -> 40
    H->>C: (20,15) SHOP_CURRENCY cheese, 20
    H->>C: (8,20) SHOP_DATA (still not owned)
    H->>C: (20,2) SHOP_ITEM_OWNED 230218
    H->>C: (8,42) BADGE_UNLOCKED (room broadcast, if fur has a badge)
    H->>C: (20,24) SHOP_EQUIPPED_SHAMAN_ITEMS
    P->>DB: save_inventory()
```

Then the player clicks the fur: `(20,18)` -> `on_equip_clothing` -> `inventory.fur = 218` -> `(20,17)` `SHOP_LOOK`.

## Gotchas

- Every handler returns silently on invalid input. There are no error messages to the client; debugging means reading the server log or the tests.
- Any exception (bad packet, `KeyError` in the catalog) is caught by `Player.handle`, and then the inventory is *not* saved for that packet.
- Field widths must match the client exactly (`short` vs `int` vs `varint`). For example the shaman skin id is a `short` in `BUY_SHAMAN_ITEM` and an `int` in `EQUIP_SHAMAN_ITEM`; getting one wrong shifts every following field.
- `on_buy_clothing` sends `SHOP_DATA` before marking the item owned on purpose; reordering breaks the client animation.
- Sale discounts apply only to fraise prices, and the server recomputes them (`discounted`) with the same rounding as the client card so the displayed price is the charged price.
- Guests can use the shop (they start with 100/100), but `Player.save_inventory` skips guests, so their purchases vanish when they disconnect.
- `send_shop` writes the outfit count as one byte; more than 255 live outfits would break the packet (the store caps it).
