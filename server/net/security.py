"""Abuse limits at the network edge (failed logins, sign-ups, connections per IP) and the security audit log."""
from __future__ import annotations

import ipaddress
import json
import logging
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, Deque, Dict

audit_log = logging.getLogger('security')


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


def audit(event: str, **fields: object) -> None:
    audit_log.info(json.dumps({'security': event, 'at': int(time.time()), **fields}, ensure_ascii=False,
                              sort_keys=True))


def is_public(ip: str) -> bool:
    # behind Docker/NAT every client shares the gateway's private address: per-IP limits would hit them all
    try:
        return ipaddress.ip_address(ip).is_global
    except ValueError:
        return False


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

    def _recent(self, table: Dict[str, Deque[float]], key: str, window: float) -> Deque[float]:
        if key not in table and len(table) >= self.limits.tracked_keys:
            del table[next(iter(table))]
        events = table.setdefault(key, deque())
        cutoff = self.clock() - window
        while events and events[0] <= cutoff:
            events.popleft()
        return events

    def login_refusal(self, ip: str, account: str) -> str:
        now = self.clock()
        if is_public(ip) and self.ip_blocked_until.get(ip, 0) > now:
            return 'ip_blocked'
        if self.account_locked_until.get(account.lower(), 0) > now:
            return 'account_locked'
        return ''

    def login_failed(self, ip: str, account: str) -> None:
        account, limits, now = account.lower(), self.limits, self.clock()
        failures = self._recent(self.account_failures, account, limits.account_window)
        failures.append(now)
        if len(failures) >= limits.account_failures:
            level = self.account_lock_level.get(account, 0)
            seconds = min(limits.account_lock * 2 ** level, limits.account_lock_max)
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

    def login_succeeded(self, account: str) -> None:
        account = account.lower()
        self.account_failures.pop(account, None)
        self.account_lock_level.pop(account, None)

    def signup_allowed(self, ip: str) -> bool:
        if not is_public(ip):
            return True
        return len(self._recent(self.signups, ip, self.limits.signup_window)) < self.limits.signups_per_ip

    def signed_up(self, ip: str) -> None:
        self._recent(self.signups, ip, self.limits.signup_window).append(self.clock())

    def connect(self, ip: str) -> bool:
        if is_public(ip) and self.connections.get(ip, 0) >= self.limits.connections_per_ip:
            return False
        self.connections[ip] = self.connections.get(ip, 0) + 1
        return True

    def disconnect(self, ip: str) -> None:
        left = self.connections.get(ip, 0) - 1
        if left > 0:
            self.connections[ip] = left
        else:
            self.connections.pop(ip, None)
