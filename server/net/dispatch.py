"""Opcode -> handler routing. Handler modules register themselves with @handles."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict


@dataclass(frozen=True)
class Route:
    handler: Callable
    saves_inventory: bool = False


ROUTES: Dict[tuple, Route] = {}


def handles(code: tuple, *, saves_inventory: bool = False):
    """Registers `handler(player, packet)` for an incoming code; `saves_inventory` persists the account after it."""

    def register(handler: Callable) -> Callable:
        if code in ROUTES:
            raise ValueError(f'{code} is already handled by {ROUTES[code].handler.__name__}')
        ROUTES[code] = Route(handler, saves_inventory)
        return handler

    return register
