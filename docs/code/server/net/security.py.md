# server/net/security.py

**What this file does.** It protects the server at the network edge against brute force and flooding, and it writes the security audit log. `Limits` holds the numbers (5 failed logins per account, 20 per IP, 3 sign-ups per IP per hour, 10 connections per IP, ...). `Throttle` keeps the in-memory counters and answers questions like "may this IP connect?", "is this account locked?", and records failures. `audit()` writes one JSON line per security event on the `security` logger. `is_public()` decides which IP addresses the per-IP limits apply to.

## Where it fits

| Direction | Files (verified with grep) |
|---|---|
| Depends on | stdlib only: `ipaddress`, `json`, `logging`, `time`, `collections.deque`, `dataclasses` |
| `Throttle` created | `server/game/world.py` (`World.__init__`: `self.throttle = throttle or Throttle()`; tests can inject one) |
| `Throttle.connect/disconnect`, `limits.login_deadline` | `server/game/player.py` (`Player.run`) |
| `login_refusal`, `login_failed`, `login_succeeded`, `signup_allowed`, `signed_up` | `server/accounts/login.py` (`on_login`, `log_in`, `on_create_account`, `sign_up`) |
| `audit` | `server/accounts/login.py`, `server/game/player.py`, `server/commands/player.py` (gift codes), `server/commands/admin.py` (roles, gift code generation) |
| Tests | `tests/test_security.py` (`Throttle` with a fake clock: lock doubling, reset on success, window expiry, IP block, private IPs never blocked, sign-up and connection limits, bounded tracking, `is_public`; live server: locked account refuses the right password, idle unlogged connection closed, oversized frame closes the connection) |

```mermaid
flowchart TB
    Run[Player.run] -->|connect / disconnect| T[Throttle]
    Run -->|"call_later(login_deadline)"| Close[close_if_not_logged_in]
    Login[accounts/login.py] -->|login_refusal / login_failed / login_succeeded| T
    Signup[accounts/login.py sign-up] -->|signup_allowed / signed_up| T
    T -->|audit| Log[(security logger: JSON lines)]
    Login -->|audit| Log
    Cmds[commands/admin.py, commands/player.py] -->|audit| Log
```

## Key ideas

| Term | Meaning |
|---|---|
| Brute force / password spraying | Trying many passwords on one account (brute force) or a few passwords on many accounts (spraying). Per-account and per-IP limits stop each. |
| Sliding window | "5 failures in the last 15 minutes": keep the timestamp of each event and forget the ones older than the window. |
| `deque` | A list optimised for adding at the right and removing at the left (`popleft`), perfect for a sliding window of timestamps. |
| Exponential backoff | Each new lock lasts twice as long as the previous one (1, 2, 4, 8 … minutes), up to a cap. |
| Monotonic clock | `time.monotonic()` never jumps back when the system clock changes. Good for measuring durations; meaningless as a date. |
| Public vs private IP | `is_global` is `True` for internet addresses, `False` for private (`10.x`, `192.168.x`, `172.16–31.x`), loopback and other special ranges. |
| NAT / Docker gateway | When many clients sit behind one router or Docker Desktop, the server sees them all with the same private address. |
| Frozen dataclass | `@dataclass(frozen=True)`: generated `__init__` and read-only fields. `Limits()` with no arguments gives the defaults. |
| Audit log | A log that records *who did what security-relevant thing when*, for later investigation. |

## Walkthrough

### Lines 1–11 — docstring and imports

```python
"""Abuse limits at the network edge (failed logins, sign-ups, connections per IP) and the security audit log."""

from __future__ import annotations

import ipaddress
import json
import logging
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, Deque, Dict
```

- Docstring: abuse limits at the network edge plus the audit log.
- `ipaddress` classifies IPs; `json` writes audit lines; `logging` sends them; `time` gives the clocks; `deque` stores timestamps; `dataclass` builds `Limits`; the `typing` names are only hints.

### Line 13 — audit logger

```python
audit_log = logging.getLogger('security')
```

- A logger named `security` (not `server.net.security`), so audit lines are easy to filter. `server/app.py` sends every logger to stdout, so they are mixed into the normal server log with a `security` source column.

### Lines 16–29 — `Limits`

```python
@dataclass(frozen=True)
class Limits:
    account_failures: int = 5
    account_window: float = 15 * 60
    account_lock: float = 60
    account_lock_max: float = 60 * 60
    ip_failures: int = 20
    ip_window: float = 15 * 60
    ip_block: float = 15 * 60
    signups_per_ip: int = 3
    signup_window: float = 60 * 60
    connections_per_ip: int = 10
    login_deadline: float = 10 * 60
    tracked_keys: int = 10_000
```

| Field | Default | Meaning |
|---|---|---|
| `account_failures` | 5 | Failed logins on one account that trigger a lock… |
| `account_window` | 900 s (15 min) | …if they happen within this window. |
| `account_lock` | 60 s | First lock length; doubles at each new lock. |
| `account_lock_max` | 3600 s (1 h) | Lock length cap. |
| `ip_failures` | 20 | Failed logins from one public IP (any accounts) that block the IP… |
| `ip_window` | 900 s | …within this window. |
| `ip_block` | 900 s | IP block length (fixed, no doubling). |
| `signups_per_ip` | 3 | Accounts one public IP may create… |
| `signup_window` | 3600 s | …per hour. |
| `connections_per_ip` | 10 | Simultaneous connections from one public IP. |
| `login_deadline` | 600 s | A connection that has not logged in after 10 minutes is closed (`Player.run`). |
| `tracked_keys` | 10 000 | Max distinct keys (accounts or IPs) per sliding-window table, so memory stays bounded. |

- Tests build smaller `Limits(...)` to run fast; `World` accepts a custom `Throttle`.

### Lines 32–35 — `audit`

```python
def audit(event: str, **fields: object) -> None:
    audit_log.info(
        json.dumps({'security': event, 'at': int(time.time()), **fields}, ensure_ascii=False, sort_keys=True)
    )
```

- Writes one JSON object per line at INFO level: `{"security": event, "at": <unix seconds>, ...fields}`.
- `ensure_ascii=False` keeps accented player names readable; `sort_keys=True` gives a stable key order, easy to grep and diff.
- Example line: `{"account": "mouse", "at": 1760000000, "ip": "203.0.113.5", "security": "login_failed"}`.
- Callers never pass passwords or hashes; the README promises that.

### Lines 38–43 — `is_public`

```python
def is_public(ip: str) -> bool:
    # behind Docker/NAT every client shares the gateway's private address: per-IP limits would hit them all
    try:
        return ipaddress.ip_address(ip).is_global
    except ValueError:
        return False
```

- The comment explains why: behind Docker or NAT every client shares the gateway's private address, so a per-IP limit would hit everyone at once.
- `is_global` is `True` only for internet-routable addresses. Anything unparsable (empty string when the peer address is unknown) counts as not public.
- Result: **per-IP limits only apply to public IPs**. Per-account limits always apply.

### Lines 46–55 — `Throttle.__init__`

```python
class Throttle:
    def __init__(self, limits: Limits = Limits(), clock: Callable[[], float] = time.monotonic):
        self.limits, self.clock = limits, clock
        self.account_failures: Dict[str, Deque[float]] = {}
        self.account_locked_until: Dict[str, float] = {}
        self.account_lock_level: Dict[str, int] = {}
        self.ip_failures: Dict[str, Deque[float]] = {}
        self.ip_blocked_until: Dict[str, float] = {}
        self.signups: Dict[str, Deque[float]] = {}
        self.connections: Dict[str, int] = {}
```

- `limits` and `clock` can be injected. Tests pass a fake clock so they can "jump" 15 minutes instantly. The default clock is `time.monotonic`.
- The default `Limits()` is created once when the function is defined; that is safe here only because `Limits` is frozen (immutable).
- Tables:
  - `account_failures`: account → deque of failure times.
  - `account_locked_until`: account → clock time when the lock ends.
  - `account_lock_level`: account → how many locks so far (drives the doubling).
  - `ip_failures`, `ip_blocked_until`: the same for IPs (no levels).
  - `signups`: IP → deque of sign-up times.
  - `connections`: IP → number of open connections.
- One `Throttle` per `World`, so all counters are shared by every connection and reset when the server restarts.

### Lines 57–64 — `_recent`

```python
    def _recent(self, table: Dict[str, Deque[float]], key: str, window: float) -> Deque[float]:
        if key not in table and len(table) >= self.limits.tracked_keys:
            del table[next(iter(table))]
        events = table.setdefault(key, deque())
        cutoff = self.clock() - window
        while events and events[0] <= cutoff:
            events.popleft()
        return events
```

- Returns the deque of events for `key` that are still inside `window`, creating it if needed.
- Lines 58–59: if the key is new and the table is full (10 000 keys), delete the **oldest inserted** key (`next(iter(table))`; dicts keep insertion order). This caps memory even if an attacker uses millions of account names.
- Line 60: `setdefault` gets the deque or inserts an empty one.
- Lines 61–63: drop timestamps at or before `now - window` from the left (they are in time order).
- The returned deque is the live object: callers `append` to it or `clear` it.

### Lines 66–72 — `login_refusal`

```python
    def login_refusal(self, ip: str, account: str) -> str:
        now = self.clock()
        if is_public(ip) and self.ip_blocked_until.get(ip, 0) > now:
            return 'ip_blocked'
        if self.account_locked_until.get(account.lower(), 0) > now:
            return 'account_locked'
        return ''
```

- Called before checking the password (`on_login` in `server/accounts/login.py`).
- Returns `'ip_blocked'` if the IP is public and still blocked, `'account_locked'` if the account (lower-cased) is still locked, else `''` (allowed).
- A refused login is answered with the generic `WRONG_LOGIN`, and the password is **not** checked, so even the right password fails while locked (`test_locked_account_refuses_even_the_right_password`). The refusal is audited once per connection (`player.refusal_logged`).

### Lines 74–94 — `login_failed`

```python
    def login_failed(self, ip: str, account: str) -> None:
        account, limits, now = account.lower(), self.limits, self.clock()
        failures = self._recent(self.account_failures, account, limits.account_window)
        failures.append(now)
        if len(failures) >= limits.account_failures:
            level = self.account_lock_level.get(account, 0)
            seconds = min(limits.account_lock * 2**level, limits.account_lock_max)
            self.account_locked_until = {key: until for key, until in self.account_locked_until.items() if until > now}
            self.account_locked_until[account] = now + seconds
            self.account_lock_level[account] = level + 1
            failures.clear()
            audit('account_locked', account=account, ip=ip, seconds=int(seconds))
        if not is_public(ip):
            return
        ip_failures = self._recent(self.ip_failures, ip, limits.ip_window)
        ip_failures.append(now)
        if len(ip_failures) >= limits.ip_failures:
            self.ip_blocked_until = {key: until for key, until in self.ip_blocked_until.items() if until > now}
            self.ip_blocked_until[ip] = now + limits.ip_block
            ip_failures.clear()
            audit('ip_blocked', ip=ip, seconds=int(limits.ip_block))
```

- Line 75: normalise the account to lower case; read limits and the current time once.
- Lines 76–77: add this failure to the account's sliding window.
- Line 78: 5 or more failures in 15 minutes →
  - Line 79: current lock level (0 the first time).
  - Line 80: lock length = `60 × 2^level`, capped at 3600: 60, 120, 240, 480, 960, 1920, 3600, 3600, …
  - Line 81: rebuild `account_locked_until` keeping only locks that have not expired. This is how that table stays small (no separate cleanup task).
  - Lines 82–83: set the lock and raise the level.
  - Line 84: clear the failures, so the next lock needs 5 new failures.
  - Line 85: audit `account_locked`.
- Lines 86–87: private IPs stop here; per-IP counting only for public IPs.
- Lines 88–94: the same pattern for the IP: 20 failures in 15 minutes → blocked 15 minutes, failures cleared, audit `ip_blocked`. No doubling for IPs.

### Lines 96–99 — `login_succeeded`

```python
    def login_succeeded(self, account: str) -> None:
        account = account.lower()
        self.account_failures.pop(account, None)
        self.account_lock_level.pop(account, None)
```

- A correct password clears the account's failure window and its lock level, so the next lock starts at 1 minute again (`test_success_resets_the_backoff`).
- It does **not** clear IP failures, and it does not remove an active lock (a locked account never reaches this point anyway, because the password is not checked).

### Lines 101–107 — sign-up limit

```python
    def signup_allowed(self, ip: str) -> bool:
        if not is_public(ip):
            return True
        return len(self._recent(self.signups, ip, self.limits.signup_window)) < self.limits.signups_per_ip

    def signed_up(self, ip: str) -> None:
        self._recent(self.signups, ip, self.limits.signup_window).append(self.clock())
```

- `signup_allowed`: private IPs are always allowed; public IPs get at most 3 sign-ups in the last hour.
- `signed_up`: records a sign-up time. It records for private IPs too (harmless; the table is capped).
- `server/accounts/login.py` calls `signup_allowed` before creating the account and `signed_up` only after it succeeded, so a failed sign-up (name taken) does not use up the quota.

### Lines 109–113 — `connect`

```python
    def connect(self, ip: str) -> bool:
        if is_public(ip) and self.connections.get(ip, 0) >= self.limits.connections_per_ip:
            return False
        self.connections[ip] = self.connections.get(ip, 0) + 1
        return True
```

- Called first thing in `Player.run`. A public IP that already has 10 open connections is refused (`False`); `Player.run` audits `connection_refused` and closes the socket.
- Otherwise the counter goes up. Private IPs are counted too but never refused.

### Lines 115–120 — `disconnect`

```python
    def disconnect(self, ip: str) -> None:
        left = self.connections.get(ip, 0) - 1
        if left > 0:
            self.connections[ip] = left
        else:
            self.connections.pop(ip, None)
```

- Called in `Player.run`'s `finally` block, so it runs on every disconnect, clean or not.
- Decrements the count and deletes the key at zero, so the table only holds IPs with open connections.

## How it behaves at runtime

An attacker on public IP `203.0.113.5` tries passwords on `Mouse`:

```mermaid
sequenceDiagram
    participant A as Attacker
    participant L as login.py
    participant T as Throttle
    participant Log as security log
    A->>L: login Mouse / wrong (x5)
    L->>T: login_refusal -> ''
    L->>L: check password (fails)
    L->>T: login_failed(ip, "Mouse")
    T->>Log: account_locked (seconds=60) on the 5th
    L->>Log: login_failed (each time)
    A->>L: login Mouse / right password
    L->>T: login_refusal -> 'account_locked'
    L->>Log: login_refused (once per connection)
    L-->>A: WRONG_LOGIN (same answer as a bad password)
```

After 60 s the lock ends. Five more failures lock it for 120 s, then 240 s, and so on up to 1 h. If the attacker sprays 20 different accounts from the same public IP within 15 minutes, the IP itself is blocked for 15 minutes.

## Gotchas

- **Everything is in memory.** A server restart forgets all locks, blocks and counters.
- **Per-IP limits never apply to private addresses** (Docker, LAN, `127.0.0.1`). On a deployment where a reverse proxy hides the real client IP, only the per-account limits protect you.
- **`account_lock_level` is never time-decayed or capped in size.** It only resets on a successful login. An account that gets locked a lot stays at the 1-hour lock until its owner logs in; the table grows by one entry per distinct locked account (bounded in practice, not by `tracked_keys`).
- **The account key is whatever was typed** (lower-cased, tag stripped by the caller), and login also accepts an e-mail. Failures on `mouse` and on the e-mail of the same account are counted separately.
- **The eviction is FIFO**, not LRU: when 10 000 keys are tracked, the first inserted one is dropped even if it is still active.
- **`Limits()` default argument** is shared between all `Throttle` instances; fine because it is frozen. Do not make `Limits` mutable without changing that.
- Times in `Throttle` are monotonic; only the `at` field of `audit` is a real Unix timestamp.
