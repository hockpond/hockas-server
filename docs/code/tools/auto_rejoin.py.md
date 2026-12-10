# tools/auto_rejoin.py

What this file does: a small Windows-only helper for collecting maps. While a packet capture is running (see `tools/capture_maps.ps1`), it keeps pressing Enter, Up, Up, Enter in the official Transformice window every few seconds. That opens the chat, recalls the last command you typed (for example `/sala racing`) and sends it again, so the game moves you to a new room with a new map, and the capture records that map. It only types while the game window is in front, pauses when you switch away, and stops when you press Esc or when the time is up.

## Where it fits

| Direction | File | Why |
|---|---|---|
| Called by | a human, on Windows | `python tools/auto_rejoin.py [--every 2] [--minutes 30]` |
| Used together with | `tools/capture_maps.ps1` -> `tools/extract_maps.py` | the capture records the maps this tool makes you visit |
| Tested by | `tests/test_auto_rejoin.py` | drives `run()` with a fake clock and fake key sender, so it runs on any OS |
| Depends on | Windows `user32.dll` / `kernel32.dll` via `ctypes` | find the window, read focus, simulate keys |
| Documented in | `README.md` "Extracting maps" | usage |

It imports nothing from `server/`.

```mermaid
flowchart LR
    you[You: /sala racing once] --> game[Transformice window]
    ar[tools/auto_rejoin.py] -->|Enter Up Up Enter| game
    game -->|new room, new map| cap[capture_maps.ps1 / pktmon]
    cap --> ex[extract_maps.py]
```

## Key ideas

- **ctypes**: a stdlib module to call functions in C libraries (DLLs on Windows) directly from Python.
- **`user32.dll` / `kernel32.dll`**: core Windows libraries. `user32` handles windows and keyboard input; `kernel32` handles processes.
- **HWND**: "handle to a window", a number Windows uses to identify a window.
- **PID**: process id, the number of a running program.
- **Virtual-key code (VK)**: Windows' number for a key: `VK_RETURN` 0x0D (Enter), `VK_UP` 0x26 (Up arrow), `VK_ESCAPE` 0x1B (Esc).
- **Scan code**: the hardware code of a key. Some games read scan codes instead of virtual keys, so the tool sends both.
- **Extended key**: keys like the arrows live on the "extended" part of the keyboard. Without the extended flag, Up could be read as numpad 8.
- **`keybd_event`**: an old but simple Windows function that injects a key-down or key-up into the system input queue, as if typed.
- **Callback**: a function you hand to another function so it can call you back. `EnumWindows` calls our function once per top-level window.
- **`time.monotonic()`**: a clock that never goes backwards (unlike wall time), good for measuring intervals.
- **Dependency injection**: `run()` takes `is_front`, `send`, `stop` and `log` as parameters instead of calling Windows directly, so the test can pass fakes.

## Walkthrough

### Lines 1–9 — docstring

```python
"""Keep hopping racing rooms in the official game so a running map capture collects new maps by itself.

In the game, type the room command once (e.g. /sala racing). Then run:
    python tools/auto_rejoin.py [--every 2] [--minutes 30]

Every few seconds it presses Enter, Up, Up, Enter in the Transformice window (opens chat, recalls the last
command, sends it), so you land in a new room with a new map. It only types while the game window is in front:
switch to another window to pause, press Esc to stop. Windows only.
"""
```

- Purpose and usage. The Up presses recall the last chat command from the game's input history. Why it takes two presses rather than one is not explained in the code (unclear; presumably a quirk of the game's chat box). The first line is the `--help` description (line 126).

### Lines 11–18 — imports

```python
from __future__ import annotations

import argparse
import ctypes
import os
import time
from ctypes import wintypes
from typing import Callable, Optional
```

- `ctypes` and `ctypes.wintypes` (Windows C types like `DWORD`, `HWND`, `BOOL`) for the Windows API; `time` for sleeping and the clock; `Callable`/`Optional` for type hints. `wintypes` imports fine on non-Windows too, which keeps the module importable by the test on Linux/macOS.

### Lines 20–23 — keys and the sequence

```python
GAME_EXE = 'transformice.exe'
VK_RETURN, VK_UP, VK_ESCAPE = 0x0D, 0x26, 0x1B
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP = 0x0001, 0x0002
SEQUENCE = (VK_RETURN, VK_UP, VK_UP, VK_RETURN)
```

- Line 20: the process name of the game (the Steam desktop build), compared in lowercase.
- Line 21: virtual-key codes for Enter, Up and Esc.
- Line 22: `keybd_event` flags: "extended key" and "this is a key release".
- Line 23: the keys sent for one room hop: open chat, history back twice, send.

### Lines 24–33 — timings and Windows constants

```python
KEY_GAP = 0.12
KEY_HOLD = 0.03
TICK = 0.05
PAUSED_TICK = 0.2
RESUME_DELAY = 1
FOCUS_DELAY = 0.5
MIN_EVERY = 2.0
KEY_DOWN_BIT = 0x8000
PATH_BUFFER_CHARS = 1024
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
```

| Constant | Value | Meaning |
|---|---|---|
| `KEY_GAP` | 0.12 s | wait between keys, so the game UI keeps up |
| `KEY_HOLD` | 0.03 s | how long a key is held down |
| `TICK` | 0.05 s | main loop sleep while active |
| `PAUSED_TICK` | 0.2 s | slower loop sleep while paused |
| `RESUME_DELAY` | 1 s | wait after the game comes back to front before typing (so your click does not mix with keys) |
| `FOCUS_DELAY` | 0.5 s | wait after bringing the game to front at start |
| `MIN_EVERY` | 2.0 s | default and minimum interval between hops |
| `KEY_DOWN_BIT` | 0x8000 | top bit of `GetAsyncKeyState`'s result = "key is down now" |
| `PATH_BUFFER_CHARS` | 1024 | buffer size for a process's file path |
| `PROCESS_QUERY_LIMITED_INFORMATION` | 0x1000 | minimal access right needed to read a process's path |

### Lines 35–36 — load the Windows DLLs

```python
user32 = ctypes.WinDLL('user32', use_last_error=True) if os.name == 'nt' else None
kernel32 = ctypes.WinDLL('kernel32', use_last_error=True) if os.name == 'nt' else None
```

- On Windows (`os.name == 'nt'`), load both DLLs; `use_last_error=True` lets code read Windows error codes via `ctypes.get_last_error()` (not used here, but harmless). On other systems they are `None`, so the module still imports (for the tests); any real Windows call would then fail, but `main()` exits first.

### Lines 39–52 — `process_name`

```python
def process_name(hwnd: int) -> str:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not handle:
        return ''
    try:
        path = ctypes.create_unicode_buffer(PATH_BUFFER_CHARS)
        path_length = wintypes.DWORD(PATH_BUFFER_CHARS)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(path_length)):
            return ''
        return os.path.basename(path.value).lower()
    finally:
        kernel32.CloseHandle(handle)
```

- Returns the lowercase exe file name of the program that owns window `hwnd`, or `''`.
- Lines 40–41: ask Windows which process owns the window; it writes the PID into `pid` (`byref` passes a pointer).
- Line 42: open that process with the smallest right that allows reading its path. `False` = the handle is not inherited by child processes.
- Lines 43–44: may fail (e.g. a protected system process): treat as "not the game".
- Lines 46–47: a 1024-character wide-string buffer, and its size (Windows updates it to the real length).
- Lines 48–49: get the full path, e.g. `C:\...\Transformice.exe`; `0` = normal Win32 path format.
- Line 50: keep only the file name, lowercased.
- Lines 51–52: always close the handle, even on early return, to avoid leaking it.

### Lines 55–66 — `find_game`

```python
def find_game() -> Optional[int]:
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd) and process_name(hwnd) == GAME_EXE:
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(visit, 0)
    return found[0] if found else None
```

- Finds the first visible top-level window that belongs to `transformice.exe`.
- Line 56: a list the callback can append to (a closure cannot rebind a plain local without `nonlocal`, but it can mutate a list).
- Line 58: `WINFUNCTYPE` turns `visit` into a C callback with the signature Windows expects: returns `BOOL`, takes a window handle and an extra `LPARAM` value.
- Lines 59–63: for each window: if visible and owned by the game, remember it and return `False`, which tells `EnumWindows` to stop. Otherwise `True` = continue.
- Line 65: run the enumeration; `0` is the unused extra argument.
- Line 66: the handle, or `None` if the game is not running.

### Lines 69–74 — `press`

```python
def press(key: int) -> None:
    flags = KEYEVENTF_EXTENDEDKEY if key == VK_UP else 0
    scan_code = user32.MapVirtualKeyW(key, 0)
    user32.keybd_event(key, scan_code, flags, 0)
    time.sleep(KEY_HOLD)
    user32.keybd_event(key, scan_code, flags | KEYEVENTF_KEYUP, 0)
```

- Simulates one key tap.
- Line 70: the Up arrow needs the extended flag.
- Line 71: convert virtual key to scan code (mode `0` = "virtual key to scan code").
- Lines 72–74: key down, hold 30 ms, key up. Input goes to whatever window has focus, which is why `run()` checks that the game is in front.

### Lines 77–78 — `esc_pressed`

```python
def esc_pressed() -> bool:
    return bool(user32.GetAsyncKeyState(VK_ESCAPE) & KEY_DOWN_BIT)
```

- `GetAsyncKeyState` reads the real keyboard state right now, regardless of which window has focus. The top bit (0x8000) is set while Esc is held down. So Esc stops the tool from any window, but only if it is held while the loop checks (every ~0.05–0.2 s, which a normal press covers).

### Lines 81–87 — `send_sequence`

```python
def send_sequence(send: Callable[[int], None], stop: Callable[[], bool]) -> bool:
    for key in SEQUENCE:
        if stop():
            return False
        send(key)
        time.sleep(KEY_GAP)
    return True
```

- Sends the 4 keys with a 0.12 s gap. Checks `stop()` before each key, so Esc can interrupt halfway. Returns `True` only if all 4 keys were sent (counted as a hop).

### Lines 90–122 — `run` (the main loop)

```python
def run(
    every: float,
    minutes: float,
    game: int,
    is_front: Callable[[], bool],
    send: Callable[[int], None],
    stop: Callable[[], bool],
    log=print,
) -> int:
    """Sends the rejoin keys every `every` seconds while the game is in front; returns how many times it did."""
    deadline = time.monotonic() + minutes * 60
    next_hop = time.monotonic()
    hops, paused = 0, False
    while time.monotonic() < deadline:
        if stop():
            log('Esc pressed: stopped')
            break
        if not is_front():
            if not paused:
                log('game not in front: paused (click the game to continue, Esc to stop)')
            paused = True
            time.sleep(PAUSED_TICK)
            continue
        if paused:
            log('resumed')
            paused, next_hop = False, time.monotonic() + RESUME_DELAY
        if time.monotonic() >= next_hop:
            if send_sequence(send, stop):
                hops += 1
                log(f'new room #{hops}')
            next_hop = time.monotonic() + every
        time.sleep(TICK)
    return hops
```

- Lines 90–98: parameters. `every` = seconds between hops, `minutes` = total run time, `game` = window handle (not used inside `run`; the focus check is in `is_front`), then the injected functions: `is_front()` "is the game focused?", `send(key)` "press this key", `stop()` "should we stop?", `log(text)` output (default `print`).
- Line 100: when to give up.
- Line 101: first hop immediately.
- Line 102: counters.
- Line 103: loop until the deadline.
- Lines 104–106: Esc: log and leave the loop (checked even while paused).
- Lines 107–112: game not focused: log "paused" only once (not every 0.2 s), sleep, try again.
- Lines 113–115: the game is focused again after a pause: log "resumed" and wait 1 s before the next hop.
- Lines 116–120: time for a hop: send the keys; count it only if fully sent; schedule the next hop `every` seconds after the sequence finished (so the real period is `every` + ~0.5 s of key time).
- Line 121: short sleep to avoid burning CPU.
- Line 122: return number of hops.

### Lines 125–144 — `main`

```python
def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--every', type=float, default=MIN_EVERY, help='seconds between room changes (min 2)')
    parser.add_argument('--minutes', type=float, default=30)
    parser.add_argument('--dry-run', action='store_true', help='only check the game window is found')
    args = parser.parse_args(argv)
    if os.name != 'nt':
        raise SystemExit('Windows only')
    game = find_game()
    if not game:
        raise SystemExit('Transformice (Steam) is not running')
    print(f'game window found ({game})')
    if args.dry_run:
        return
    user32.SetForegroundWindow(game)
    time.sleep(FOCUS_DELAY)
    hops = run(
        max(args.every, MIN_EVERY), args.minutes, game, lambda: user32.GetForegroundWindow() == game, press, esc_pressed
    )
    print(f'done: {hops} room changes')
```

- Lines 127–129: options: interval (default 2 s), duration (default 30 min), and `--dry-run` to just check the window is found.
- Lines 131–132: refuse to run outside Windows (`SystemExit` with a message prints it and exits with code 1).
- Lines 133–135: find the game or exit.
- Lines 137–138: dry run stops here.
- Lines 139–140: bring the game to front and wait half a second. Windows may refuse to change focus in some cases (focus-stealing rules); then the loop simply starts "paused" until you click the game.
- Lines 141–143: run with the real functions. `max(..., MIN_EVERY)` enforces the 2 s minimum even if you pass `--every 0.5`. `is_front` compares the current foreground window with the game's handle.
- Line 144: summary.

### Lines 147–148 — entry point

```python
if __name__ == '__main__':
    main()
```

## How it behaves at runtime

1. In the official game you type `/sala racing` once.
2. You start a capture (`capture_maps.ps1 -Start`), then `python tools/auto_rejoin.py --minutes 10`.
3. It finds the game window and focuses it; prints `game window found (...)`.
4. At t = 0 it sends Enter, Up, Up, Enter -> the game re-runs `/sala racing` -> new room, new map -> `new room #1`.
5. About every 2.5 s it repeats.
6. You click another window: `game not in front: paused ...`. You click the game: `resumed`, then 1 s later it continues.
7. You press Esc: `Esc pressed: stopped`, then `done: N room changes`.
8. You stop the capture (`capture_maps.ps1 -Stop`) and the maps are extracted.

`tests/test_auto_rejoin.py` patches `time.monotonic` and `time.sleep` with a fake clock (sleep just advances the clock), so 15 simulated seconds run instantly:

| Test | Proves |
|---|---|
| `test_sends_enter_up_up_enter_every_few_seconds` | with `every=3.5` over 0.25 min, 4 hops happen, the first 4 keys are `0x0D, 0x26, 0x26, 0x0D`, and 16 keys total |
| `test_pauses_when_the_game_is_not_in_front` | no keys while not in front, and "paused" is logged once |
| `test_esc_stops` | stop after 5 s gives 2 hops and logs `Esc pressed: stopped` |

## Gotchas

- **Windows only**, and only for the Steam/desktop `transformice.exe`; a browser or other launcher window is not found.
- **Keys go to the focused window.** The focus check protects you, but between the check and the key there is a tiny window where focus could change.
- The game's last chat command must be the room command; if you type something else in chat, the tool will repeat that instead.
- Esc is read globally: pressing Esc in any program stops the tool.
- The real period is `every` + about 0.5 s (4 keys x 0.12 s gap + key holds).
- `GetForegroundWindow` is called without a declared return type, so ctypes treats the handle as a C `int`. Window handles normally fit in 32 bits so the comparison works, but this is an assumption, not a guarantee.
- Simulated input may be blocked if the game runs as administrator and the script does not (Windows UIPI).
