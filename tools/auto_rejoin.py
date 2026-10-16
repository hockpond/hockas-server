"""Keep hopping racing rooms in the official game so a running map capture collects new maps by itself.

In the game, type the room command once (e.g. /sala racing). Then run:
    python tools/auto_rejoin.py [--every 2] [--minutes 30]

Every few seconds it presses Enter, Up, Up, Enter in the Transformice window (opens chat, recalls the last
command, sends it), so you land in a new room with a new map. It only types while the game window is in front:
switch to another window to pause, press Esc to stop. Windows only.
"""

from __future__ import annotations

import argparse
import ctypes
import os
import time
from ctypes import wintypes
from typing import Callable, Optional

GAME_EXE = 'transformice.exe'
VK_RETURN, VK_UP, VK_ESCAPE = 0x0D, 0x26, 0x1B
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP = 0x0001, 0x0002
SEQUENCE = (VK_RETURN, VK_UP, VK_UP, VK_RETURN)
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

user32 = ctypes.WinDLL('user32', use_last_error=True) if os.name == 'nt' else None
kernel32 = ctypes.WinDLL('kernel32', use_last_error=True) if os.name == 'nt' else None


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


def press(key: int) -> None:
    flags = KEYEVENTF_EXTENDEDKEY if key == VK_UP else 0
    scan_code = user32.MapVirtualKeyW(key, 0)
    user32.keybd_event(key, scan_code, flags, 0)
    time.sleep(KEY_HOLD)
    user32.keybd_event(key, scan_code, flags | KEYEVENTF_KEYUP, 0)


def esc_pressed() -> bool:
    return bool(user32.GetAsyncKeyState(VK_ESCAPE) & KEY_DOWN_BIT)


def send_sequence(send: Callable[[int], None], stop: Callable[[], bool]) -> bool:
    for key in SEQUENCE:
        if stop():
            return False
        send(key)
        time.sleep(KEY_GAP)
    return True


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


if __name__ == '__main__':
    main()
