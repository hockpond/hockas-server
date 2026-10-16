# server/commands/registry.py

**What this file does.** It is the chat-command system. When a player types `/something argument` in chat, the client sends packet `(6, 26)`; this file finds the command by name, checks that the player is allowed to use it, and calls it. Command modules register commands with the `@command('name', roles=...)` decorator, which fills the `COMMANDS` table. The file also answers tab-completion (packet `(28, 48)`): it completes a partial name or lists the matching commands the player may use.

## Where it fits

| Direction | Files (verified with grep) |
|---|---|
| Depends on | `server/accounts/roles.py` (`Role`), `server/game/messages.py` (`send_message`), `server/net/dispatch.py` (`handles`), `server/net/opcodes.py`, `server/net/protocol.py` |
| Registers commands with `@command` | `server/commands/room.py`, `server/commands/player.py`, `server/commands/moderation.py`, `server/commands/admin.py`, `server/funcorp/handlers.py`, `server/tribes/house.py` |
| Imports `STAFF` / `MODERATORS` | `server/commands/room.py` |
| Registered as a packet handler | itself: `@handles(Incoming.COMPLETE_COMMAND)` and `@handles(Incoming.COMMAND)`; it is imported (and thus registered) by the command modules listed in `HANDLER_MODULES` in `server/app.py` |
| Tests | `tests/test_commands.py` (e.g. `test_tab_completes_only_allowed_commands`, `test_players_cant_use_staff_commands`, `test_admin_commands_need_admin`) |

```mermaid
flowchart LR
    Client -->|"6,26 '/np @123'"| OC[on_command]
    OC -->|"COMMANDS['np']"| Entry[Command]
    Entry -->|can_use?| Action["next_map(player, '@123')"]
    Client -->|"28,48 'n'"| OCC[on_complete_command]
    OCC --> AC[available_commands]
    Mods[room.py, player.py, moderation.py, admin.py, funcorp, tribes/house] -->|"@command(...)"| CMDS[(COMMANDS)]
```

## Key ideas

| Term | Meaning |
|---|---|
| Chat command | A chat line starting with `/`. The client sends it as a separate packet, not as chat. |
| Role | A staff rank stored per account, as an `IntEnum` in `server/accounts/roles.py`: `ARBITRE` (3), `MODERATOR` (5), `ADMIN` (10), `MAPCREW` (11), `LUATEAM` (12), `FUNCORP` (13), `FASHION_SQUAD` (15). |
| `IntEnum` | An enum whose members are also ints, so `Role.ADMIN == 10` and a list of ints can be checked with `Role.ADMIN in roles`. |
| `player.has_role(*roles)` | `True` if the player is an **admin** or has any of the given roles (`server/game/player.py`). Admins pass every role check. |
| Dataclass (frozen) | Auto-generated `__init__` with read-only fields. |
| `TYPE_CHECKING` | `typing.TYPE_CHECKING` is `False` at runtime and `True` for type checkers. Imports under it are for type hints only and avoid import cycles (`Player` imports a lot). |
| Tab completion | Pressing Tab in the chat box after `/n` asks the server which commands start with `n`. |
| Colour tags | Server messages use tags the client turns into colours: `<R>` red, `<J>` yellow, `<BL>` blue-grey, `<V>` teal, `<N>` light grey, `<G>` dark grey, `<ROSE>` pink, etc. (names come from the client; exact colours are client-defined). |

## Walkthrough

### Lines 1–15 — docstring and imports

```python
"""Chat commands (/name argument): registration, permissions, completion and dispatch."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Dict, List, Optional, Tuple

from server.accounts.roles import Role
from server.game.messages import send_message
from server.net.dispatch import handles
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import Packet, PacketReader

if TYPE_CHECKING:
    from server.game.player import Player
```

- Docstring: registration, permissions, completion and dispatch of chat commands.
- `dataclass` for `Command`; typing helpers for hints.
- `Role` for the staff constants; `send_message` writes a line in the player's chat; `handles` registers the two packet handlers; `Incoming`/`Outgoing` codes; `Packet`/`PacketReader` for the wire format.
- `Player` is imported only for type checking (no runtime cycle).

### Lines 18–22 — `Command`

```python
@dataclass(frozen=True)
class Command:
    action: Callable[[Player, str], None]
    roles: Tuple[Role, ...] = ()
    allowed: Optional[Callable[[Player], bool]] = None  # who may use it besides `roles`
```

- `action`: the function to run, `action(player, argument)` where `argument` is the text after the command name (already stripped).
- `roles`: roles allowed to use it; an empty tuple means **everyone**.
- `allowed`: an optional extra check `allowed(player) -> bool` that grants access to players **without** the roles. Example: in `server/commands/room.py`, `/np` is for staff *or* tribe members with the "load map" right in their own tribe house.

### Lines 25–51 — `COMMANDS` and `CLIENT_COMMANDS`

```python
COMMANDS: Dict[str, Command] = {}
CLIENT_COMMANDS = (
    'help',
    'code',
    'room',
    'salonauto',
    'roominfo',
    'version',
    'clavier',
    'fullscreen',
    'menu',
    'music',
    'nosouris',
    'w',
    'c',
    't',
    'tc',
    'silence',
    'silence*',
    'clear',
    'ignore',
    'chat',
    'friend',
    'who',
    'font',
    'fontsize',
)
```

- `COMMANDS`: name → `Command`. One entry per alias (`/profil`, `/profile`, … each get an entry pointing to the same `Command`).
- `CLIENT_COMMANDS`: commands the **client handles itself** (help, room change, whisper `/w`, chat channels `/c` `/t` `/tc`, `/friend`, font settings, ...). The server never runs them; they are listed only so tab completion offers them too.

### Lines 52–54 — constants

```python
MAX_LISTED_COMPLETIONS = 40
STAFF = (Role.MAPCREW, Role.MODERATOR)
MODERATORS = (Role.MODERATOR,)
```

- `MAX_LISTED_COMPLETIONS = 40`: at most 40 matches are printed in chat; more are shown as `...`.
- `STAFF = (MAPCREW, MODERATOR)`: role set for map commands such as `/np`.
- `MODERATORS = (MODERATOR,)`: role set for room-control commands such as `/ch`, `/sy`, `/neige`.
- Remember that admins pass any role check via `has_role`.

### Lines 57–65 — `command` decorator

```python
def command(*names: str, roles: Tuple[Role, ...] = (), allowed: Optional[Callable[[Player], bool]] = None):
    def register(action: Callable[[Player, str], None]) -> Callable[[Player, str], None]:
        for name in names:
            if name in COMMANDS:
                raise ValueError(f'/{name} is already registered')
            COMMANDS[name] = Command(action, roles, allowed)
        return action

    return register
```

- `command(*names, roles=(), allowed=None)` is a decorator factory: `@command('mort', 'kill', 'die')` registers three aliases for the same function.
- Lines 59–62: for each name, refuse duplicates with `ValueError` (caught at import time, so two modules cannot silently fight over a name), then store a `Command`.
- Line 63: returns the function unchanged, so it can still be called directly.
- It can also be called without `@`: `command(mode)(go_to_mode(mode))` in `server/commands/room.py` registers generated functions in a loop.

### Lines 68–69 — `can_use`

```python
def can_use(player: Player, entry: Command) -> bool:
    return not entry.roles or player.has_role(*entry.roles) or bool(entry.allowed and entry.allowed(player))
```

- Allowed if: the command has no roles (public), **or** the player has one of the roles (admins always do), **or** the `allowed` callback says yes.
- `bool(entry.allowed and entry.allowed(player))` turns "no callback" (`None`) into `False`.

### Lines 72–73 — `available_commands`

```python
def available_commands(player: Player) -> List[str]:
    return sorted({name for name, entry in COMMANDS.items() if can_use(player, entry)} | set(CLIENT_COMMANDS))
```

- The names this player may use, plus every client-side command, without duplicates (set union), sorted alphabetically. Only used for tab completion.

### Lines 76–84 — tab completion handler

```python
@handles(Incoming.COMPLETE_COMMAND)
def on_complete_command(player: Player, packet: PacketReader) -> None:
    prefix = packet.utf().strip().lstrip('/').lower()
    matches = [name for name in available_commands(player) if name.startswith(prefix)]
    if len(matches) == 1:
        player.send(Packet(Outgoing.COMPLETED_COMMAND).utf(matches[0]))
    elif matches:
        shown = '  '.join('/' + name for name in matches[:MAX_LISTED_COMPLETIONS])
        send_message(player, '<BL>' + shown + ('  ...' if len(matches) > MAX_LISTED_COMPLETIONS else ''))
```

- Line 76: registered for incoming packet `(28, 48)`.
- Line 78: read the typed text, trim spaces, drop leading `/`, lower-case it.
- Line 79: every available name that starts with it. An empty prefix matches everything.
- Lines 80–81: exactly one match → send `Outgoing.COMPLETED_COMMAND` with the full name; the client fills it into the chat box.
- Lines 82–84: several matches → print them in chat (`/a  /b  /c`), at most 40, with `  ...` appended when cut. No match → no answer.
- A regular player never sees staff commands here (`test_tab_completes_only_allowed_commands`).

### Lines 87–92 — command handler

```python
@handles(Incoming.COMMAND)
def on_command(player: Player, packet: PacketReader) -> None:
    name, _, argument = packet.utf().strip().lstrip('/').partition(' ')
    entry = COMMANDS.get(name.lower())
    if entry and can_use(player, entry):
        entry.action(player, argument.strip())
```

- Line 87: registered for incoming packet `(6, 26)`.
- Line 89: read the text, trim, drop leading `/`, and split at the **first** space: `'ban Mouse 2 spam'` → name `ban`, argument `Mouse 2 spam`.
- Line 90: look up the lower-cased name (so `/NP` works).
- Lines 91–92: if the command exists and the player may use it, run it with the trimmed argument.
- Unknown commands and forbidden ones are **silently ignored**: a player cannot even learn that a staff command exists (`test_players_cant_use_staff_commands`).

## How it behaves at runtime

A moderator types `/ch Mouse` in chat:

```mermaid
sequenceDiagram
    participant C as Client
    participant P as Player.handle
    participant R as on_command
    participant A as choose_shaman (room.py)
    C->>P: packet 6,26 utf("ch Mouse")
    P->>R: ROUTES[(6,26)](player, reader)
    R->>R: name="ch", argument="Mouse"
    R->>R: COMMANDS["ch"]: roles=(MODERATOR,), allowed=loads_house_maps
    R->>R: can_use -> has_role(MODERATOR) = True
    R->>A: choose_shaman(player, "Mouse")
    A-->>C: "Mouse will be the next shaman" (translated, to the room)
```

## Gotchas

- **Silence is a feature.** No "unknown command" or "permission denied" message is ever sent. When a command "does nothing", check the role, the alias spelling and whether its module is imported.
- **Registration needs an import.** A new command module must be listed in `HANDLER_MODULES` (`server/app.py`) or imported by a listed module.
- **Aliases are global.** Two modules cannot register the same alias; the second import raises `ValueError` and the server will not start.
- **Admins bypass every role check** through `Player.has_role`, but *not* custom checks inside the action (e.g. `/pw` checks the room owner itself).
- **`roles=()` means public.** Commands that should be restricted but do their own check inside (like `/ban`, which falls back to a vote) are registered without roles on purpose.
- **Only the first space splits.** The argument keeps internal spaces; each command parses it further itself.
- Roles changed with `/setrole` take effect on the server immediately (`target.roles` is updated), but the client only shows them after logging in again.
