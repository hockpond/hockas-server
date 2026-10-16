# server/commands/admin.py

**What this file does.** It defines the commands only administrators can use: schedule or cancel a server shutdown with countdown warnings (`/shutdown`), change the current round's time (`/setroundtime`), respawn a mouse (`/respawn`), set an account's staff roles (`/setrole`), give or take cheese and fraises (`/givecheese`, `/givefraises`), generate single-use gift codes (`/gencode`), and give consumable items (`/giveitem`). Role changes and gift-code generation are written to the security audit log.

## Where it fits

| Direction | Files (verified with grep) |
|---|---|
| Depends on | `server/accounts/roles.py` (`Role`, `parse_role`), `server/commands/registry.py` (`command`), `server/commands/room.py` (`player_in_room`), `server/consumables/items.py` (`CATALOG`, `give`), `server/game/messages.py` (`send_message`), `server/net/opcodes.py`, `server/net/protocol.py`, `server/net/security.py` (`audit`), `server/shop/catalog.py` (`CODE_REWARDS`), `server/shop/gift_codes.py` (`MAX_PER_BATCH = 100`, `show`) |
| Uses on `World` | `world.players()`, `world.find_player()`, `world.accounts`, `world.gift_codes`, `world.shutdown_task`, `world.stopped` (the event `server/app.py` `serve` waits on) |
| Imported by | `server/app.py` (`HANDLER_MODULES`) only |
| Command-line twins | `tools/set_role.py` (same as `/setrole`), `tools/gen_codes.py` (same as `/gencode`) |
| Tests | `tests/test_commands.py`: `test_admin_commands_need_admin`, `test_set_round_time_and_respawn`, `test_set_role_and_give_currency`, `test_shutdown_warns_and_stops`; `tests/test_gift_codes.py`: `test_admin_generates_and_player_redeems`, `test_guests_and_non_admins` |

```mermaid
flowchart LR
    Reg[registry.on_command] -->|"roles=(ADMIN,)"| Admin[admin.py]
    Admin -->|shutdown task| World[World.stopped / shutdown_task]
    World --> Serve[app.serve exits]
    Admin -->|set_roles / add_shop_currency| DB[(accounts.db)]
    Admin -->|generate| GC[shop/gift_codes.py]
    Admin -->|give| Items[consumables/items.py]
    Admin -->|audit| Log[security log]
```

## Key ideas

| Term | Meaning |
|---|---|
| Admin | `Role.ADMIN = 10`. `Player.has_role` returns `True` for admins whatever role is asked, so admins can also use every moderator command. |
| asyncio task | `asyncio.create_task(coro)` runs a coroutine in the background and returns a `Task` that can later be `cancel()`led. |
| `loop.time()` | The event loop's monotonic clock (seconds). Used to compute a fixed deadline so warnings do not drift. |
| Cheese / fraises | The two shop currencies. In memory they are `inventory.cheese` / `inventory.strawberries`; in the database `shop_cheese` / `shop_fraise`. |
| Consumable | Usable items in the inventory bag (e.g. fireworks, pufferfish, ball), defined in `server/data/consumables.json`, each with a maximum stack (`item.max`). |
| Gift code | A random single-use code redeemed with `/codecadeau` (see `server/commands/player.py`). |

## Walkthrough

### Lines 1–22 — docstring and imports

```python
"""Admin commands: server shutdown, round time, respawn, roles, currency and consumables."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Optional

from server.accounts.roles import Role, parse_role
from server.commands.registry import command
from server.commands.room import player_in_room
from server.consumables.items import CATALOG
from server.consumables.items import give as give_consumable
from server.game.messages import send_message
from server.net.opcodes import Outgoing
from server.net.protocol import Packet
from server.net.security import audit
from server.shop.catalog import CODE_REWARDS
from server.shop.gift_codes import MAX_PER_BATCH, show

if TYPE_CHECKING:
    from server.game.player import Player
    from server.game.world import World
```

- Docstring lists the admin features.
- `asyncio` for the shutdown task; `Optional` hint.
- `give` is imported as `give_consumable` to make its meaning clear at the call site.
- `Player` and `World` only for type hints.

### Lines 24–27 — constants

```python
ADMIN = (Role.ADMIN,)
WARNING_SECONDS = (600, 300, 120, 60, 30, 10)
MAX_ROUND_SECONDS = 32767
CURRENCY_IDS = {'cheese': 0, 'fraises': 1}
```

- `ADMIN`: the role tuple for every command here.
- `WARNING_SECONDS`: when to repeat the shutdown warning: 10 min, 5 min, 2 min, 1 min, 30 s, 10 s before the end.
- `MAX_ROUND_SECONDS = 32767`: the largest value of a signed 16-bit short, because `ROUND_TIME` sends the time as a short.
- `CURRENCY_IDS`: the byte the client expects in `CURRENCY_RECEIVED`: 0 = cheese, 1 = fraises.

### Lines 30–36 — `parse_delay`

```python
def parse_delay(text: str) -> Optional[int]:
    text = text.strip().lower() or '1'
    in_seconds = text.endswith('s')
    number = text[:-1] if in_seconds else text
    if not number.isdigit():
        return None
    return int(number) if in_seconds else int(number) * 60
```

- Turns the `/shutdown` argument into seconds, or `None` if invalid.
- Empty → `'1'` → 1 minute. `'5'` → 5 minutes (300 s). `'30s'` → 30 seconds. `'0'` → 0 (immediately). `'s'`, `'abc'`, `'-5'` → `None`.

### Lines 39–41 — `warn_players`

```python
def warn_players(world: World, seconds_left: int) -> None:
    for player in world.players():
        player.send(Packet(Outgoing.SERVER_SHUTDOWN).int(seconds_left * 1000))
```

- Sends `SERVER_SHUTDOWN (28, 88)` with the time left in **milliseconds** to every player in a room. The client shows its "server restarting" banner.

### Lines 44–55 — `shut_down`

```python
async def shut_down(world: World, seconds: int) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    warn_players(world, seconds)
    for seconds_left in WARNING_SECONDS:
        if seconds_left < seconds:
            await asyncio.sleep(max(0.0, deadline - seconds_left - loop.time()))
            warn_players(world, seconds_left)
    await asyncio.sleep(max(0.0, deadline - loop.time()))
    for player in list(world.players()):
        player.writer.close()
    world.stopped.set()
```

- Line 46: fix the deadline once (`now + seconds`).
- Line 47: warn immediately with the full delay.
- Lines 48–51: for each warning time shorter than the delay, sleep until `deadline - seconds_left`, then warn. Computing from the deadline (not "sleep N seconds") keeps the warnings on time even if the loop was busy. `max(0.0, ...)` avoids negative sleeps.
- Line 52: sleep until the deadline.
- Lines 53–54: close every player's connection (snapshot with `list`, since closing changes rooms).
- Line 55: set `world.stopped`; `serve` in `server/app.py` was waiting on it and now shuts the listener down, so the process exits.

### Lines 58–62 — `cancel_shutdown`

```python
def cancel_shutdown(world: World) -> bool:
    if not world.shutdown_task or world.shutdown_task.done():
        return False
    world.shutdown_task.cancel()
    return True
```

- Cancels the running shutdown task if there is one that has not finished. Returns whether it cancelled something.

### Lines 65–76 — `/shutdown`, `/reboot`

```python
@command('shutdown', 'reboot', roles=ADMIN)
def shutdown(player: Player, argument: str) -> None:
    world = player.world
    if argument.strip() == 'off':
        if cancel_shutdown(world):
            send_message(player, '<J>Shutdown cancelled.')
        return
    seconds = parse_delay(argument)
    if seconds is None:
        return send_message(player, '<R>/shutdown [minutes | <seconds>s | off]')
    cancel_shutdown(world)
    world.shutdown_task = asyncio.create_task(shut_down(world, seconds))
```

- `/shutdown off`: cancel; confirm only if something was cancelled.
- Otherwise parse the delay; invalid → usage line `/shutdown [minutes | <seconds>s | off]`.
- Line 75: a new `/shutdown` replaces any pending one.
- Line 76: start the countdown in the background and remember it in `world.shutdown_task` (so it can be cancelled and tests can check it).
- `/reboot` is an alias; the server does not restart itself. Restarting is up to whatever runs it (Docker restart policy, systemd, a shell loop).

### Lines 79–86 — `/setroundtime`, `/settime`

```python
@command('setroundtime', 'settime', roles=ADMIN)
def set_round_time(player: Player, argument: str) -> None:
    if not player.room:
        return
    if not argument.isdigit() or not 0 < int(argument) <= MAX_ROUND_SECONDS:
        return send_message(player, '<R>/setroundtime <seconds>')
    player.room.set_round_time(int(argument))
    send_message(player, f'<J>Round time set to <BL>{argument}</BL> seconds.')
```

- Needs a room and a whole number from 1 to 32767.
- `room.set_round_time(n)` moves the round's end to `now + n` seconds and broadcasts the new time to the room.

### Lines 89–99 — `/respawn`

```python
@command('respawn', roles=ADMIN)
def respawn(player: Player, argument: str) -> None:
    room = player.room
    if not room:
        return
    target = player_in_room(room, argument) if argument else player
    if not target:
        return send_message(player, f'<R>{argument} is not in this room.')
    target.is_dead = target.has_finished = target.has_cheese = False
    room.respawn(target)
    send_message(player, f'<V>{target.name}</V> <J>respawned.')
```

- Respawns yourself, or a named player in **your** room.
- Line 97: reset the round flags (alive, not finished, no cheese).
- Line 98: `room.respawn` re-creates the mouse at the spawn point for everyone (it broadcasts "left" then "joined").
- Line 99: confirmation.

### Lines 102–126 — `/setrole`, `/setroles`

```python
@command('setrole', 'setroles', roles=ADMIN)
def set_roles(player: Player, argument: str) -> None:
    words = argument.split()
    if not words:
        return send_message(
            player, '<R>/setrole <name> [roles...]  (' + ', '.join(role.name.lower() for role in Role) + ')'
        )
    account = player.world.accounts.get(words[0])
    if not account:
        return send_message(player, f'<R>No account named {words[0]}.')
    try:
        roles = sorted({parse_role(word) for word in words[1:]})
    except KeyError as error:
        return send_message(player, f'<R>Unknown role {error.args[0].lower()}.')
    role_names = [role.name.lower() for role in roles]
    player.world.accounts.set_roles(account.name, [int(role) for role in roles])
    audit('roles_changed', account=account.name, by=player.name, roles=role_names)
    target = player.world.find_player(account.name)
    if target:
        target.roles = [int(role) for role in roles]
    send_message(
        player,
        f'<V>{account.name}</V> <J>roles: <BL>{", ".join(role_names) or "none"}</BL>.'
        + (' They must log in again for the client to show it.' if target else ''),
    )
```

- Lines 104–108: no argument → usage line listing every role name (`arbitre, moderator, admin, mapcrew, luateam, funcorp, fashion_squad`).
- Lines 109–111: the account must exist (offline is fine).
- Lines 112–115: parse each role word (`parse_role` upper-cases and turns `-` into `_`, so `fashion-squad` works). An unknown word raises `KeyError`, reported as `Unknown role <word>.` A set removes duplicates; sorting gives a stable order.
- Line 116: role names for messages and the audit log.
- Line 117: save the roles as ints in the database. The roles **replace** the old ones; giving no roles removes all.
- Line 118: audit `roles_changed` with the account, who did it and the new roles.
- Lines 119–121: if the player is online, update their in-memory roles at once (permissions change immediately).
- Lines 122–126: confirmation; if online, it adds that they must log in again for the **client** to show it (name colour, staff menus come from the login packet).

### Lines 129–153 — `give_currency`

```python
def give_currency(player: Player, argument: str, currency: str) -> None:
    words = argument.split()
    if len(words) != 2 or not words[1].lstrip('-').isdigit():
        return send_message(player, f'<R>/give{currency} <name> <amount>')
    amount = int(words[1])
    target = player.world.find_player(words[0])
    if target and not target.is_guest:
        inventory = target.inventory
        if currency == 'cheese':
            inventory.cheese = max(0, inventory.cheese + amount)
            total = inventory.cheese
        else:
            inventory.strawberries = max(0, inventory.strawberries + amount)
            total = inventory.strawberries
        target.save_inventory()
        if amount > 0:
            target.send(Packet(Outgoing.CURRENCY_RECEIVED).byte(CURRENCY_IDS[currency]).int(amount))
        name = target.name
    else:
        account = player.world.accounts.get(words[0])
        if not account:
            return send_message(player, f'<R>No account named {words[0]}.')
        total = player.world.accounts.add_shop_currency(account.name, currency == 'cheese', amount)
        name = account.name
    send_message(player, f'<V>{name}</V> <J>now has <BL>{total}</BL> {currency}.')
```

- Shared by `/givecheese` and `/givefraises`. Format: `<name> <amount>`; the amount may be negative (`-50` takes away).
- Lines 134–146: **online registered player**: change the in-memory inventory, never below 0, save it to the database, and if the amount is positive send `CURRENCY_RECEIVED` so the client shows a "+N" notice.
- Lines 147–152: **offline account** (or an online guest, which has no account): update the database directly with `add_shop_currency` (also clamped at 0 in SQL) and get the new total. A guest name (`*Souris...`) has no account, so the admin gets `No account named ...`.
- Line 153: confirmation with the new total.

### Lines 156–167 — `/gencode`, `/gencodes`

```python
@command('gencode', 'gencodes', roles=ADMIN)
def generate_gift_codes(player: Player, argument: str) -> None:
    words = argument.lower().split()
    count = int(words[0]) if words and words[0].isdigit() else 1
    reward = words[-1] if words and not words[-1].isdigit() else 'japan_expo'
    if not 0 < count <= MAX_PER_BATCH or reward not in CODE_REWARDS or len(words) > 2:
        return send_message(player, f'<R>/gencode [1-{MAX_PER_BATCH}] [{" | ".join(CODE_REWARDS)}]')
    codes = player.world.gift_codes.generate(reward, count, player.name)
    audit('gift_codes_generated', by=player.name, reward=reward, count=count)
    send_message(player, f'<J>{count} {reward} code(s), single use, type them in /code:')
    for code in codes:
        send_message(player, f'<V>{show(code)}')
```

- Line 158: lower-cased words.
- Line 159: count = first word if it is a number, else 1.
- Line 160: reward = last word if it is not a number, else `japan_expo`.
- Line 161: valid when 1 ≤ count ≤ 100 (`MAX_PER_BATCH`), the reward exists in `CODE_REWARDS`, and there are at most 2 words. So `/gencode`, `/gencode 5`, `/gencode japan_expo`, `/gencode 5 japan_expo` all work.
- Line 163: generate and store the codes (random, unique, recorded with the admin as author).
- Line 164: audit how many were generated and by whom. The codes themselves are **not** logged.
- Lines 165–167: list the codes in the admin's chat, formatted with dashes by `show()`.

### Lines 170–177 — `/givecheese`, `/givefraises`, `/givestrawberries`

```python
@command('givecheese', roles=ADMIN)
def give_cheese(player: Player, argument: str) -> None:
    give_currency(player, argument, 'cheese')


@command('givefraises', 'givestrawberries', roles=ADMIN)
def give_fraises(player: Player, argument: str) -> None:
    give_currency(player, argument, 'fraises')
```

- Thin wrappers around `give_currency` with the currency name.

### Lines 180–197 — `/giveitem`, `/giveitems`

```python
@command('giveitem', 'giveitems', roles=ADMIN)
def give_item(player: Player, argument: str) -> None:
    words = argument.split()
    valid_item = len(words) >= 2 and (words[1].isdigit() or words[1].lower() == 'all')
    valid_amount = len(words) == 2 or (len(words) == 3 and words[2].lstrip('-').isdigit())
    if not (valid_item and valid_amount):
        return send_message(player, '<R>/giveitem <player> <item id | all> [amount]')
    target = player.world.find_player(words[0])
    if not target or target.is_guest:
        return send_message(player, f'<R>{words[0]} is not online.')
    item_ids = sorted(CATALOG) if words[1].lower() == 'all' else [int(words[1])]
    if item_ids[0] not in CATALOG:
        return send_message(player, f'<R>Unknown item {words[1]}.')
    amount = int(words[2]) if len(words) == 3 else 1
    for item_id in item_ids:
        give_consumable(target, item_id, amount)
    what = f'{len(item_ids)} items' if len(item_ids) > 1 else CATALOG[item_ids[0]].name
    send_message(player, f'<V>{target.name}</V> <J>got <BL>{amount}</BL> x {what}.')
```

- Format: `<player> <item id | all> [amount]`; amount may be negative.
- Lines 183–186: validate the shape; otherwise show the usage line.
- Lines 187–189: target must be online and registered.
- Line 190: `all` → every consumable id in the catalogue (sorted); otherwise the one id.
- Lines 191–192: unknown id → error. (For `all` this check is always true.)
- Line 193: default amount 1.
- Lines 194–195: `give_consumable` adds the amount, clamped between 0 and the item's maximum stack, saves it, and updates the client (count change or full inventory refresh).
- Lines 196–197: confirmation with the **requested** amount and either `N items` or the item's name.

## How it behaves at runtime

`/shutdown 2` (two minutes):

```mermaid
sequenceDiagram
    participant A as Admin
    participant S as shutdown command
    participant T as shut_down task
    participant P as All players
    participant Srv as app.serve
    A->>S: /shutdown 2
    S->>T: create_task(shut_down(world, 120))
    T->>P: SERVER_SHUTDOWN 120000 ms
    Note over T: 120 s is not < 120, skip; next thresholds 60, 30, 10
    T->>P: at -60 s: 60000 ms
    T->>P: at -30 s: 30000 ms
    T->>P: at -10 s: 10000 ms
    T->>P: at 0: close connections
    T->>Srv: world.stopped.set()
    Srv-->>Srv: close listener, log "stopped", exit
```

`/shutdown off` before the end cancels the task; no further warnings are sent.

## Gotchas

- **Cancelling does not tell players.** After `/shutdown off` no packet is sent, so the client's countdown banner may stay until it runs out. (Whether the client hides it by itself is not visible in this repo.)
- **`/shutdown 0` stops at once**; a typo like `/shutdown 60` means 60 **minutes**, not seconds (`60s` for seconds).
- **`/reboot` only stops** the server.
- **`/setrole` replaces all roles**, and an admin can remove their own admin role with `/setrole <self>`.
- **Currency for players who are connected but not yet in a room** goes through the database path; their in-memory inventory may overwrite it at their next save. Rare (only during login).
- **`/giveitem` reports the requested amount**, not what was actually added after clamping to the stack limit.
- **Gift codes appear in the admin's chat**: anyone looking at that screen can read them (they are not written to the log).
- Everything here is limited by `roles=ADMIN`; non-admins get no answer at all (`test_admin_commands_need_admin`).
