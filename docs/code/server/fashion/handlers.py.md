# server/fashion/handlers.py

**What this file does.** This module handles the Fashion Squad packets. Staff with the Fashion Squad role (or admins) open two windows: one to add/remove ready-made *outfits*, one to add/remove *sales* (a percent off an item's strawberry price). Ordinary players see the effect in the shop: they can open an outfit's details (which parts they already own and what the rest costs) and buy the whole outfit at once with an extra 20% off, after which it is put on. Storage and dates are in `server/fashion/store.py`; prices, payments and shop packets are reused from `server/shop/`.

## Where it fits

| Direction | File | What it uses |
|---|---|---|
| Depends on | `server/fashion/store.py` | `LIVE`, `SHAMAN_PREFIX`, `Outfit`, `Sale`, `discounted`, `parse_date`, `show_date`; `world.fashion` (a `Fashion`) |
| Depends on | `server/shop/handlers.py` | `discounted_fraise_price`, `pay`, `promotion`, `send_look`, `send_shop` |
| Depends on | `server/shop/catalog.py`, `server/shop/inventory.py` | `FUR_CATEGORY`, `clothing_id`, `DEFAULT_FUR`, `Inventory` |
| Depends on | `server/accounts/roles.py` | `Role.FASHION_SQUAD` |
| Depends on | `server/game/messages.py` | `send_message` (chat line to one player) |
| Depends on | `server/net/dispatch.py`, `opcodes.py`, `protocol.py` | `@handles`, packet codes, `Packet` / `PacketReader` |
| Imported by | `server/app.py` | listed as `'server.fashion.handlers'` so its handlers register |
| Tested by | `tests/test_fashion.py` | squad-only menu, adding/removing outfits, buying an outfit, sales and discounts, relative dates |

```mermaid
flowchart TB
    staff((Fashion Squad client)) -- "(149,12..18)" --> fh[fashion/handlers.py]
    player((player client)) -- "(100,31) details, (20,27) buy" --> fh
    fh --> store[fashion/store.py<br/>world.fashion]
    fh --> shop[shop/handlers.py<br/>pay, send_shop, send_look, promotion]
    fh -- "broadcast promotion" --> everyone((all players in rooms))
```

## Key ideas

| Term | Meaning |
|---|---|
| Look string | `fur;item0,item1,...,item11`, each item an index in its category, optionally followed by `_hex+hex` colours. Example: `5;0,12_ff0000,0,...` = fur 5, eyes 12 coloured red. |
| Part | One clothing item of an outfit: `(item id, colours)`; a *priced part* adds its fraise price. The fur counts as a part unless it is the default fur 1. |
| Role | Staff permission (`IntEnum` = an enum whose members are also integers). `player.has_role(...)` is true for the given roles and always for admins. |
| Fraise | Strawberries, the premium currency. Outfits are always paid in strawberries. |
| Promotion packet | Tells a client to show or hide the sale ribbon on a shop item. |
| Chat colour tags | Text like `<R>...`, `<J>...`, `<V>...` is the client's colour markup (red for errors, yellow and a highlight colour for confirmations). |
| `str.partition(sep)` | Splits at the first `sep` into `(before, sep, after)`; never fails, `after` is `''` if `sep` is absent. |

## Walkthrough

### Lines 1–1 — module docstring
```python
"""Fashion Squad menu (outfits, sales) and what they do in the shop: ready-made outfits and fraise discounts."""
```
- Staff menus plus their effects in the shop.

### Lines 3–19 — imports
```python
from __future__ import annotations

from typing import TYPE_CHECKING, List, Optional, Tuple

from server.accounts.roles import Role
from server.fashion.store import LIVE, SHAMAN_PREFIX, Outfit, Sale, discounted, parse_date, show_date
from server.game.messages import send_message
from server.net.dispatch import handles
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import Packet, PacketReader
from server.shop.catalog import FUR_CATEGORY, clothing_id
from server.shop.handlers import discounted_fraise_price, pay, promotion, send_look, send_shop
from server.shop.inventory import DEFAULT_FUR, Inventory

if TYPE_CHECKING:
    from server.game.player import Player
    from server.game.world import World
```
- Hints (`TYPE_CHECKING`, `List`, `Optional`, `Tuple`), the role enum, the store helpers, chat messages, networking, catalog id helpers, shop functions and inventory constants.
- `Player` and `World` are imported only for type checkers, avoiding a circular import.

### Lines 21–28 — constants and type aliases
```python
FASHION_SQUAD = (Role.FASHION_SQUAD,)
OUTFIT_DISCOUNT = 20
MAX_NAME = 50
OWNED, FOR_SALE, FREE, NO_CUSTOMIZATION = 0, 1, 2, 3
OUTFIT_SLOT_PART = -1

Part = Tuple[int, Optional[List[int]]]
PricedPart = Tuple[int, Optional[List[int]], int]
```
- `FASHION_SQUAD`: tuple of roles allowed to use the staff windows (admins are allowed by `has_role` anyway).
- `OUTFIT_DISCOUNT = 20`: buying a whole outfit takes another 20% off the missing parts.
- `MAX_NAME = 50`: maximum outfit name length.
- Part states sent in the details packet: `OWNED = 0`, `FOR_SALE = 1`, `FREE = 2`, and `NO_CUSTOMIZATION = 3` (a customisation-state byte, always this value here).
- `OUTFIT_SLOT_PART = -1`: id of a placeholder first part the details packet always starts with (see `on_outfit_details`).
- `Part` and `PricedPart`: readable names for the tuples used below.

### Lines 31–32 — `parse_colors`
```python
def parse_colors(text: str) -> Optional[List[int]]:
    return [int(hex_color, 16) for hex_color in text.split('+')] if text else None
```
- `'ff0000+ff00'` -> `[0xFF0000, 0xFF00]`; empty text -> `None` (no custom colours). Bad hex raises `ValueError`, caught by `parse_look`.

### Lines 35–37 — `fur_index`
```python
def fur_index(look: str) -> int:
    fur, _, _ = look.partition(';')
    return int(fur.split('_')[0])
```
- Takes the part before `;` and drops any `_colours`, returning the fur number as an `int` (raises `ValueError` if it is not a number).

### Lines 40–52 — `parse_look`
```python
def parse_look(look: str) -> Optional[List[Part]]:
    """Clothing ids (and colours) worn in a `fur;item,item_hex+hex,...` look; None if it isn't one."""
    _, _, items = look.partition(';')
    try:
        fur = fur_index(look)
        parts: List[Part] = [(clothing_id(FUR_CATEGORY, fur), None)] if fur != DEFAULT_FUR else []
        for category, entry in enumerate(items.split(',') if items else []):
            index, _, colors = entry.partition('_')
            if int(index):
                parts.append((clothing_id(category, int(index)), parse_colors(colors)))
    except ValueError:
        return None
    return parts
```
- Turns a look string into a list of parts, or `None` if the text is not a valid look.
- Line 42: `items` is everything after `;` (empty if there is no `;`).
- Line 45: the fur becomes a part (category 22) unless it is the default fur, which everyone owns.
- Lines 46–49: each comma-separated entry is a category in order (`enumerate` gives 0, 1, 2...). An entry is `index` or `index_colours`; index `0` means the slot is empty and is skipped; otherwise the clothing id and parsed colours are added.
- Line 50: any non-number (`int('x')`, bad hex) makes the whole look invalid.

### Lines 55–56 — `is_fashion_squad`
```python
def is_fashion_squad(player: Player) -> bool:
    return player.has_role(*FASHION_SQUAD)
```
- Permission check used by every staff handler.

### Lines 59–65 — `send_outfits_window`
```python
def send_outfits_window(player: Player) -> None:
    outfits = player.world.fashion.outfits()
    packet = Packet(Outgoing.FASHION_OUTFITS).int(len(outfits))
    for outfit in outfits:
        packet.int(outfit.id).utf(outfit.name).byte(outfit.background).utf(show_date(outfit.starts)).utf(outfit.look)
        packet.byte(outfit.status)
    player.send(packet)
```
- Sends the staff outfits list (all outfits, scheduled too): count (`int`), then per outfit id (`int`), name, background (`byte`), start date as display text, look, and status (`byte`: 0 past, 1 live, 2 scheduled).

### Lines 68–74 — `send_sales_window`
```python
def send_sales_window(player: Player) -> None:
    sales = player.world.fashion.sales()
    packet = Packet(Outgoing.FASHION_SALES).varint(len(sales))
    for sale in sales:
        packet.varint(sale.id).utf(sale.label).utf(show_date(sale.starts)).utf(show_date(sale.ends))
        packet.varint(sale.percent).varint(sale.status)
    player.send(packet)
```
- Sends the staff sales list: count, then per sale id, label (`143` or `s143`), start and end as text, percent and status. This packet uses varints for numbers, unlike the outfits one.

### Lines 77–79 — `broadcast_promotion`
```python
def broadcast_promotion(world: World, sale: Sale, active: bool) -> None:
    for online in world.players():
        online.send(promotion(sale, active))
```
- Sends a sale ribbon (on or off) to every player who is in a room, so the change is visible without reopening the shop.

### Lines 82–90 — `outfit_parts`
```python
def outfit_parts(player: Player, outfit: Outfit) -> List[PricedPart]:
    """(item id, colours, fraise price) of each part the player doesn't own yet."""
    catalog, owned = player.world.catalog, player.inventory.clothing
    parts = []
    for item_id, colors in parse_look(outfit.look) or []:
        item = catalog.sold_clothing(item_id)
        if item and item_id not in owned:
            parts.append((item_id, colors, discounted_fraise_price(player, True, item_id, item.fraise_price)))
    return parts
```
- For one player and one outfit, lists the parts they still need to buy: `(item id, colours from the look, fraise price after any live sale)`.
- Parts not sold in the shop (`sold_clothing` is `None`, e.g. gift-code items) and parts already owned are skipped.
- `parse_look(...) or []` treats an invalid stored look as "no parts".

### Lines 93–95 — `outfit_prices`
```python
def outfit_prices(parts: List[PricedPart]) -> Tuple[int, int]:
    full_price = sum(price for _, _, price in parts)
    return full_price, sum(discounted(price, OUTFIT_DISCOUNT) for _, _, price in parts)
```
- Returns `(full price, outfit price)`: the sum of the parts' prices, and the sum after taking `OUTFIT_DISCOUNT` off each part separately (each rounded like the client does).

### Lines 98–101 — `part_state`
```python
def part_state(price: Optional[int]) -> int:
    if price is None:
        return OWNED
    return FOR_SALE if price else FREE
```
- No price (the part is not in the "to buy" list) -> `OWNED`; price `0` (an item with no strawberry price, i.e. cheese-only) -> `FREE`; otherwise `FOR_SALE`.

### Lines 104–111 — `wear_look`
```python
def wear_look(inventory: Inventory, look: str) -> None:
    fur = fur_index(look)
    if fur == DEFAULT_FUR or clothing_id(FUR_CATEGORY, fur) in inventory.clothing:
        inventory.fur = fur
    _, _, items = look.partition(';')
    worn = [int(entry.partition('_')[0]) for entry in items.split(',')] if items else []
    slots = len(inventory.worn)
    inventory.worn = (worn + [0] * slots)[:slots]
```
- Puts an outfit's look on the player.
- Lines 105–107: change the fur only if it is the default fur or the player owns it.
- Line 109: the worn indexes from the look, colours stripped.
- Lines 110–111: pad with zeros and cut to exactly the number of slots (12), so a short or long look never breaks `inventory.worn`.

### Lines 114–117 — `on_fashion_outfits`
```python
@handles(Incoming.FASHION_OUTFITS)
def on_fashion_outfits(player: Player, packet: PacketReader) -> None:
    if is_fashion_squad(player):
        send_outfits_window(player)
```
- Staff opened the outfits window: send it. Non-staff get nothing.

### Lines 120–139 — `on_add_fashion_outfit`
```python
@handles(Incoming.ADD_FASHION_OUTFIT)
def on_add_fashion_outfit(player: Player, packet: PacketReader) -> None:
    name, background, date_text, look = packet.utf().strip(), packet.short(), packet.utf(), packet.utf().strip()
    if not is_fashion_squad(player):
        return
    starts = parse_date(date_text)
    parts = parse_look(look)
    unknown = [item_id for item_id, _ in parts or [] if not player.world.catalog.sold_clothing(item_id)]
    if not name or len(name) > MAX_NAME:
        send_message(player, '<R>Outfit name missing or too long.')
    elif starts is None:
        send_message(player, '<R>Unknown date. Use dd/mm/yyyy or dd/mm/yyyy hh:mm (empty = now).')
    elif parts is None or not 0 <= background <= 255:
        send_message(player, '<R>Invalid look or background.')
    elif unknown:
        send_message(player, '<R>Not in the shop: ' + ', '.join(map(str, unknown)))
    else:
        player.world.fashion.add_outfit(name, background, starts, look)
        send_message(player, f'<J>Outfit <V>{name}</V> added for {show_date(starts)}.')
    send_outfits_window(player)
```
- Line 122 reads name, background (`short`), date text and look, all in packet order.
- Line 123: non-staff stop here, silently.
- Lines 125–127: parse the date and look; collect any part that the shop does not sell.
- Lines 128–135: validate in order and reply with the first problem: name empty or longer than 50; bad date; invalid look or background outside 0–255 (it is sent as one byte); unknown items (listed by id).
- Lines 136–138: otherwise save the outfit and confirm with its start date.
- Line 139: always resend the window so the staff list is current.

### Lines 142–149 — `on_remove_fashion_outfit`
```python
@handles(Incoming.REMOVE_FASHION_OUTFIT)
def on_remove_fashion_outfit(player: Player, packet: PacketReader) -> None:
    outfit_id = packet.int()
    if not is_fashion_squad(player):
        return
    if player.world.fashion.remove_outfit(outfit_id):
        send_message(player, f'<J>Outfit {outfit_id} removed.')
    send_outfits_window(player)
```
- Reads the outfit id; staff only. Confirms if a row was deleted, then resends the window either way.

### Lines 152–155 — `on_fashion_sales`
```python
@handles(Incoming.FASHION_SALES)
def on_fashion_sales(player: Player, packet: PacketReader) -> None:
    if is_fashion_squad(player):
        send_sales_window(player)
```
- Staff opened the sales window: send it.

### Lines 158–180 — `on_add_fashion_sale`
```python
@handles(Incoming.ADD_FASHION_SALE)
def on_add_fashion_sale(player: Player, packet: PacketReader) -> None:
    item_text, start_text, end_text, percent = packet.utf().strip().lower(), packet.utf(), packet.utf(), packet.byte()
    if not is_fashion_squad(player):
        return
    shaman = item_text.startswith(SHAMAN_PREFIX)
    number = item_text[len(SHAMAN_PREFIX) :] if shaman else item_text
    item_id = int(number) if number.isdigit() else -1
    catalog = player.world.catalog
    clothing = not shaman and catalog.sold_clothing(item_id) is not None
    starts, ends = parse_date(start_text), parse_date(end_text)
    if not clothing and item_id not in catalog.shaman:
        send_message(player, f'<R>Unknown item "{item_text}" (clothing id, or s + shaman item id).')
    elif starts is None or ends is None or ends <= starts:
        send_message(player, '<R>Dates: dd/mm/yyyy or dd/mm/yyyy hh:mm, end after start (empty start = now).')
    elif not 0 < percent < 100:
        send_message(player, '<R>Sale amount must be 1 to 99 (%).')
    else:
        sale = player.world.fashion.add_sale(clothing, item_id, starts, ends, percent)
        if sale.status == LIVE:
            broadcast_promotion(player.world, sale, True)
        send_message(player, f'<J>Sale <V>{sale.label}</V> -{percent}% from {show_date(starts)} to {show_date(ends)}.')
    send_sales_window(player)
```
- Line 160 reads the item text (trimmed, lower-cased), start and end text, and percent (`byte`).
- Lines 163–165: `s143` means shaman skin 143, `143` means clothing 143. Anything that is not digits becomes `-1` (never a real id).
- Line 167: it is a clothing sale only if no `s` prefix *and* the id is a clothing item sold in the shop.
- Line 168: parse both dates (empty start = now; empty end = now too, which then fails the `ends <= starts` check).
- Lines 169–174: validate: the item must be sold clothing or a known shaman skin; dates valid with end after start; percent 1–99.
- Lines 176–179: save; if it is already live, broadcast the ribbon to everyone; confirm in chat.
- Line 180: resend the window.

### Lines 183–193 — `on_remove_fashion_sale`
```python
@handles(Incoming.REMOVE_FASHION_SALE)
def on_remove_fashion_sale(player: Player, packet: PacketReader) -> None:
    sale_id = packet.int()
    if not is_fashion_squad(player):
        return
    sale = player.world.fashion.remove_sale(sale_id)
    if sale:
        if sale.status == LIVE:
            broadcast_promotion(player.world, sale, False)
        send_message(player, f'<J>Sale <V>{sale.label}</V> removed.')
    send_sales_window(player)
```
- Reads the sale id (`int`); staff only.
- If a sale was removed while it was live, broadcast `active=False` so every client drops the ribbon; confirm in chat. Then resend the window.

### Lines 196–212 — `on_outfit_details`
```python
@handles(Incoming.OUTFIT_DETAILS)
def on_outfit_details(player: Player, packet: PacketReader) -> None:
    outfit = player.world.fashion.outfit(packet.short())
    if not outfit:
        return
    parts = outfit_parts(player, outfit)
    missing_prices = {item_id: price for item_id, _, price in parts}
    worn = [item_id for item_id, _ in parse_look(outfit.look) or [] if item_id in player.world.catalog.clothing]
    details = Packet(Outgoing.OUTFIT_DETAILS).short(outfit.id).byte(0).utf(outfit.look).byte(len(worn) + 1)
    details.int(OUTFIT_SLOT_PART).byte(OWNED).short(0).short(0).byte(NO_CUSTOMIZATION).short(0).short(0)
    for item_id in worn:
        price = missing_prices.get(item_id)
        full_price = price or 0
        details.int(item_id).byte(part_state(price)).short(full_price).short(discounted(full_price, OUTFIT_DISCOUNT))
        details.byte(NO_CUSTOMIZATION).short(0).short(0)
    full_price, outfit_price = outfit_prices(parts)
    player.send(details.short(full_price).short(outfit_price))
```
- A player clicked an outfit in the shop. Reads the outfit id (`short`); `fashion.outfit` only finds live outfits.
- Line 201–202: parts still to buy and their prices, as a dict id -> price.
- Line 203: every part of the look that exists in the catalog (including the fur part).
- Line 204: header: outfit id, a `0` byte, the look, and the number of parts (`+1` for the placeholder).
- Line 205: the placeholder part `-1`, owned, prices 0, no customisation, two zero shorts.
- Lines 206–210: per part: id, state, full price, price with the outfit discount, no customisation, two zero shorts.
- Lines 211–212: totals: full price and outfit price (`short`s), then send.

### Lines 215–233 — `on_buy_outfit`
```python
@handles(Incoming.BUY_OUTFIT, saves_inventory=True)
def on_buy_outfit(player: Player, packet: PacketReader) -> None:
    outfit = player.world.fashion.outfit(packet.short())
    if not outfit or player.is_guest:
        return
    parts = outfit_parts(player, outfit)
    _, outfit_price = outfit_prices(parts)
    if outfit_price and not pay(player, True, 0, outfit_price):
        return
    inventory = player.inventory
    for item_id, colors, _ in parts:
        inventory.clothing[item_id] = colors
    for item_id, colors in parse_look(outfit.look) or []:
        if colors and item_id in inventory.clothing:
            inventory.clothing[item_id] = colors
    wear_look(inventory, outfit.look)
    send_shop(player)
    send_look(player)
    send_message(player, f'<J>You bought the outfit <V>{outfit.name}</V>.')
```
- Reads the outfit id; unknown/not-live outfits and guests are ignored.
- Lines 220–223: compute the outfit price; if it is not zero, pay it in strawberries (cheese price `0` = not payable in cheese). Failure stops everything.
- Lines 225–226: add every missing part with the look's colours.
- Lines 227–229: for parts the player already owned, apply the outfit's colours too (only when the look defines colours).
- Line 230: put the outfit on.
- Lines 231–233: refresh the shop and preview and confirm in chat. `saves_inventory=True` then saves the inventory.

## How it behaves at runtime

```mermaid
sequenceDiagram
    participant S as Fashion Squad client
    participant P as Player client
    participant H as fashion/handlers.py
    participant F as world.fashion (SQLite)
    S->>H: (149,13) ADD_FASHION_OUTFIT "Pirate", 3, "", "1;12,0,..."
    H->>F: add_outfit(...)  (starts = now)
    H-->>S: chat "Outfit Pirate added", (144,22) outfits window
    P->>H: (20,15) OPEN_SHOP (shop/handlers.py)
    H-->>P: SHOP_DATA includes "Pirate" (live)
    P->>H: (100,31) OUTFIT_DETAILS id
    H-->>P: parts: hat 12 FOR_SALE 40 -> 32, totals 40 / 32
    P->>H: (20,27) BUY_OUTFIT id
    H->>H: pay 32 strawberries, add hat 12, wear look
    H-->>P: SHOP_CURRENCY, SHOP_DATA, SHOP_LOOK, chat "You bought the outfit Pirate."
```

## Gotchas

- Discounts stack: a part on a 25% sale is first discounted by the sale, then the outfit takes 20% off that price.
- Parts with no strawberry price (cheese-only items) are listed as `FREE` and are given for nothing when the outfit is bought, because outfits are paid in strawberries only.
- The details packet uses `catalog.clothing` (includes gift-code-only items) while prices use `sold_clothing` (excludes them). Such a part would show as `OWNED` even when it is not. `on_add_fashion_outfit` refuses non-sold items, so this only matters if the catalog changes after an outfit was saved.
- `wear_look` sets every slot of the look even if the player does not own that item (for example an item removed from the shop later); only the fur is checked.
- Staff handlers return silently for non-staff; nothing is logged.
- In `on_add_fashion_sale` an id without `s` that is not sold clothing but is a shaman skin id is saved as a *shaman* sale (`clothing` is `False`).
- `broadcast_promotion` reaches only players currently in a room (`World.players()` walks the rooms). Others get it next time they log in or open the shop (`send_promotions`).
- Prices in the details packet are 2-byte `short`s: `Packet.short` raises `struct.error` above 65535, so an outfit whose total exceeds that would fail to send (real prices are far below).
