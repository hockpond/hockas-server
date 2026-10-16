# server/net/dispatch.py

**What this file does.** It is the packet router. It holds one global dictionary, `ROUTES`, that maps an incoming packet code such as `(26, 8)` to the Python function that handles it. Handler modules fill this dictionary at import time with the `@handles(code)` decorator. The connection loop in `server/game/player.py` looks every incoming packet up in `ROUTES` and calls the matching function. A route can also say "save this player's inventory to the database after the handler runs".

## Where it fits

| Direction | Files (verified with grep) |
|---|---|
| Depends on | `dataclasses`, `typing` (stdlib only) |
| Uses `@handles` | `server/accounts/login.py`, `server/commands/registry.py`, `server/commands/player.py`, `server/consumables/handlers.py`, `server/fashion/handlers.py`, `server/funcorp/handlers.py`, `server/game/gameplay.py`, `server/game/room_list.py`, `server/progression/handlers.py`, `server/shop/handlers.py`, `server/social/handlers.py`, `server/tribes/house.py` |
| Reads `ROUTES` | `server/game/player.py` (`Player.handle`) |
| Triggers registration | `server/app.py` imports every module in `HANDLER_MODULES` |
| Tests | `tests/test_login_rules.py` (`DispatchTest`: every `Incoming` code is routed, shop routes save inventory, a code can only be handled once) |

```mermaid
flowchart LR
    App[server/app.py imports HANDLER_MODULES] --> Mods[handler modules]
    Mods -->|"@handles(code) at import"| ROUTES[(ROUTES dict)]
    Player[game/player.py Player.handle] -->|"ROUTES.get(code)"| ROUTES
    ROUTES -->|Route.handler| Call["handler(player, PacketReader)"]
```

## Key ideas

| Term | Meaning |
|---|---|
| Decorator | A function that receives another function when it is defined (`@handles(...)` above `def ...`). Here it registers the function and returns it unchanged. |
| Decorator factory | `handles(code)` is called first with the arguments; it *returns* the real decorator (`register`). That is why it is written `@handles(code)` with parentheses. |
| Closure | `register` remembers `code` and `saves_inventory` from the outer call even after `handles` has returned. |
| Dataclass | `@dataclass` writes `__init__`, `__repr__` and `__eq__` for you from the annotated fields. `frozen=True` makes instances read-only (assigning a field raises). |
| Keyword-only argument | The `*` in `handles(code, *, saves_inventory=False)` forces `saves_inventory` to be passed by name: `@handles(X, saves_inventory=True)`. |
| Registry pattern | Modules add themselves to a shared table when imported, so the core loop never needs to know them by name. |

## Walkthrough

### Lines 1–6 — docstring and imports

```python
"""Opcode -> handler routing. Handler modules register themselves with @handles."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict
```

- Docstring: the module routes opcodes to handlers; handler modules register themselves.
- `from __future__ import annotations` keeps type hints as strings (consistent across the codebase).
- `dataclass` builds the `Route` record; `Callable` and `Dict` are type hints only.

### Lines 9–12 — `Route`

```python
@dataclass(frozen=True)
class Route:
    handler: Callable
    saves_inventory: bool = False
```

- One entry of the routing table.
- `handler`: the function to call, with signature `handler(player, packet)` where `packet` is a `PacketReader`.
- `saves_inventory`: if `True`, `Player.handle` calls `player.save_inventory()` after the handler returns without error. Shop handlers use it (e.g. `Incoming.BUY_CLOTHING`) so a purchase is written to SQLite right away. `Player.save_inventory` does nothing for guests.
- `frozen=True`: a route cannot be changed after registration.

### Line 15 — `ROUTES`

```python
ROUTES: Dict[tuple, Route] = {}
```

- The global table: `(category, code)` tuple → `Route`. It starts empty and is filled as modules are imported. It lives for the whole process and is shared by every connection.

### Lines 18–27 — `handles`

```python
def handles(code: tuple, *, saves_inventory: bool = False):
    """Registers `handler(player, packet)` for an incoming code; `saves_inventory` persists the account after it."""

    def register(handler: Callable) -> Callable:
        if code in ROUTES:
            raise ValueError(f'{code} is already handled by {ROUTES[code].handler.__name__}')
        ROUTES[code] = Route(handler, saves_inventory)
        return handler

    return register
```

- Line 18: `handles(code, *, saves_inventory=False)` is the decorator factory.
- Line 19: docstring states the handler signature and what `saves_inventory` does.
- Line 21: `register` is the actual decorator; Python calls it with the decorated function.
- Lines 22–23: refuse a second handler for the same code, naming the existing one. This turns a silent override (whichever module is imported last wins) into an import-time crash. Tested by `test_a_code_can_only_be_handled_once`.
- Line 24: store the route.
- Line 25: return the function unchanged, so it can still be called directly (e.g. by tests or other modules).
- Line 27: `handles(...)` returns `register`.

Example from `server/shop/handlers.py` (lines 164–166):

```python
@handles(Incoming.BUY_CLOTHING, saves_inventory=True)
def on_buy_clothing(player: Player, packet: PacketReader) -> None:
    item_id, use_strawberries = packet.int(), packet.byte() == 1
```

## How it behaves at runtime

1. `python -m server` imports `server/app.py`, which imports each module in `HANDLER_MODULES`. Each `@handles` line runs once and fills `ROUTES`.
2. A client sends a packet. `Player.run` reads it with `read_frame`, then `Player.handle(data)`:
   - splits `code = (data[0], data[1])`, `payload = data[2:]`;
   - `route = ROUTES.get(code)`; **unknown codes are silently ignored**;
   - calls `route.handler(self, PacketReader(payload))`;
   - if `route.saves_inventory`, calls `self.save_inventory()`;
   - any exception is caught and logged (at most a few times per connection), so one bad packet never kills the connection.

```mermaid
sequenceDiagram
    participant C as Client
    participant P as Player.handle
    participant R as ROUTES
    participant H as handler
    C->>P: packet 20,19 (buy clothing)
    P->>R: ROUTES.get((20, 19))
    R-->>P: Route(on_buy..., saves_inventory=True)
    P->>H: handler(player, PacketReader(payload))
    H-->>P: returns
    P->>P: player.save_inventory()
```

## Gotchas

- **Registration happens only on import.** A new handler module that is not listed in `HANDLER_MODULES` in `server/app.py` (or imported by one that is) is never registered, and its packets are silently dropped. `tests/test_login_rules.py` catches missing routes only for codes listed in `Incoming`.
- **Importing a handler module twice is fine** (Python caches modules), but defining the same code in two modules raises `ValueError` at startup.
- **No login check here (nor in `Player.handle`).** A client may send any routed code before logging in. Handlers protect themselves, mostly by checking `player.room` (still `None` until the login joins a room) or `player.is_guest`. Keep that in mind when writing a new handler.
- **Inventory is saved only when the handler returns normally.** If it raises, nothing is saved (which is what you want for a half-done purchase).
- `ROUTES` is global, so tests that start several servers in one process share it. That is fine because it only holds functions.
