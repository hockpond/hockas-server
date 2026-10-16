# tests/test_auto_rejoin.py

## What this file does

Tests for `tools/auto_rejoin.py`, a Windows helper that keeps pressing Enter, Up, Up, Enter in the official game window
so the player hops to a new room (and a map capture keeps seeing new maps). The tests never touch Windows: they call
the tool's pure `run()` loop with fake callbacks and a **fake clock**, so minutes of "time" pass instantly. They prove
the key sequence and rhythm, the pause while the game is not in front, and that Esc stops the loop.

## Where it fits

- Tests: `tools/auto_rejoin.py` (`run`, which uses `time.monotonic`, `time.sleep`, `send_sequence`, `SEQUENCE`).
- No server, no database, no `support` import.
- The Windows-only parts of the tool (`ctypes` calls in `find_game`, `press`, `esc_pressed`) are not exercised;
  `user32`/`kernel32` are `None` off Windows, and `run()` does not use them.

```mermaid
flowchart LR
    T[tests/test_auto_rejoin.py] -->|mock.patch time.monotonic / time.sleep| AR[tools/auto_rejoin.py run]
    T -->|is_front, send, stop, log callbacks| AR
```

## Key ideas

| Term | Meaning |
|---|---|
| `mock.patch.multiple(obj, a=..., b=...)` | Temporarily replaces several attributes of `obj`. `start()` applies it, `stop()` restores the originals. |
| Fake clock | `self.clock` is a one-element list holding the "current time". `monotonic` returns it and `sleep` adds to it, so no real waiting happens. A list is used so the lambda and the method can share and change the same value. |
| `auto_rejoin.time` | The `time` module as imported by the tool. Patching `auto_rejoin.time.monotonic` patches the real `time` module object (it is the same object), but only during the test. |
| Virtual-key codes | Windows key numbers: `0x0D` Enter, `0x26` Up arrow, `0x1B` Esc. |
| Hop | One full Enter-Up-Up-Enter sequence = one room change. `run()` returns how many hops it did. |

## Walkthrough

### Lines 1–4 — imports

```python
import unittest
from unittest import mock

from tools import auto_rejoin
```

- `unittest` and `mock` from the standard library.
- `from tools import auto_rejoin`: the module under test (the repository root must be on `sys.path`, which `unittest discover` from the repo root provides).

### Lines 7–13 — setUp: fake clock and recorders

```python
class AutoRejoinTest(unittest.TestCase):
    def setUp(self):
        self.clock = [0.0]
        patcher = mock.patch.multiple(auto_rejoin.time, monotonic=lambda: self.clock[0], sleep=self.advance)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sent, self.logs = [], []
```

- `self.clock = [0.0]` starts virtual time at 0.
- Line 10: replaces `time.monotonic` with "read the fake clock" and `time.sleep` with `self.advance`.
- Lines 11–12: applies the patch and registers `patcher.stop` so the real functions come back after each test.
- `self.sent` records every key code "pressed"; `self.logs` records every log line.

### Lines 15–16 — advance: the fake sleep

```python
    def advance(self, seconds):
        self.clock[0] += seconds
```

- Instead of waiting, moves the fake clock forward by `seconds`.

### Lines 18–19 — run_for: call the tool with test callbacks

```python
    def run_for(self, minutes, is_front=lambda: True, stop=lambda: False):
        return auto_rejoin.run(3.5, minutes, 1, is_front, self.sent.append, stop, self.logs.append)
```

- Calls `auto_rejoin.run(every=3.5, minutes, game=1, is_front, send, stop, log)`.
- `send=self.sent.append` records keys; `log=self.logs.append` records messages.
- Defaults: the game is always in front and Esc is never pressed.

### Lines 21–25 — test_sends_enter_up_up_enter_every_few_seconds

```python
    def test_sends_enter_up_up_enter_every_few_seconds(self):
        hops = self.run_for(0.25)
        self.assertEqual(hops, 4)
        self.assertEqual(self.sent[:4], [0x0D, 0x26, 0x26, 0x0D])
        self.assertEqual(len(self.sent), 16)
```

- Runs for 0.25 minutes = 15 virtual seconds with a hop every 3.5 s.
- Each hop presses 4 keys with a 0.12 s gap (`KEY_GAP`), so it lasts 0.48 s, then the next hop is scheduled 3.5 s later. Hops start at about t = 0, 4.0, 8.0 and 12.1 s; the next would be after 15 s. So `hops == 4`.
- The first four keys are Enter (`0x0D`), Up (`0x26`), Up, Enter.
- 4 hops x 4 keys = 16 keys sent.

### Lines 27–30 — test_pauses_when_the_game_is_not_in_front

```python
    def test_pauses_when_the_game_is_not_in_front(self):
        self.assertEqual(self.run_for(0.25, is_front=lambda: False), 0)
        self.assertEqual(self.sent, [])
        self.assertEqual(sum('paused' in line for line in self.logs), 1)
```

- With `is_front` always `False`, nothing is sent and `run` returns 0.
- The "paused" message is logged exactly once, not on every 0.2 s check: the tool remembers it is already paused.

### Lines 32–34 — test_esc_stops

```python
    def test_esc_stops(self):
        self.assertEqual(self.run_for(10, stop=lambda: self.clock[0] > 5), 2)
        self.assertIn('Esc pressed: stopped', self.logs)
```

- Asks for 10 minutes, but `stop()` becomes true once the fake clock passes 5 s.
- Hops at t ≈ 0 and t ≈ 4 happen, then the loop sees Esc and stops: 2 hops.
- The log contains the exact line `Esc pressed: stopped`.

### Lines 37–38 — run as a script

```python
if __name__ == '__main__':
    unittest.main()
```

- Allows `python tests/test_auto_rejoin.py`.

## How it behaves at runtime

`test_esc_stops` with the fake clock:

| Virtual time (s) | What `run()` does |
|---|---|
| 0.00 | `stop()` false, game in front, `next_hop` reached: sends Enter, Up, Up, Enter (0.12 s apart), hop 1 |
| 0.48 | schedules `next_hop = 3.98`, sleeps 0.05 s per tick |
| ~4.0 | hop 2, `next_hop ≈ 7.5` |
| ~5.0 | `stop()` returns true: logs `Esc pressed: stopped`, breaks, returns 2 |

`send_sequence` also checks `stop()` before each key, so a hop interrupted half-way is not counted.

## Gotchas

- The expected hop counts depend on the tool's timing constants (`KEY_GAP = 0.12`, `TICK = 0.05`). Changing them can
  change `hops` in these tests even though the logic is right.
- `run()` is the only tested function; the Windows API code (finding the window, `keybd_event`) is untested here.
- The fake `sleep` never yields to anything else; that is fine because `run()` is plain synchronous code.
- `every` below `MIN_EVERY` (2 s) is only clamped in `main()`, not in `run()`; the test passes 3.5 directly.
