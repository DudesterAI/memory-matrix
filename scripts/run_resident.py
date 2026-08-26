from __future__ import annotations

import os
import sys
import time

import memory_service


STARTUP_TIMEOUT_SECONDS = 4.0
VK_F2 = 0x71


def maintenance_requested(timeout: float = STARTUP_TIMEOUT_SECONDS) -> bool:
    """Observe F2 without consuming console input; skip delay when noninteractive."""
    if os.name != "nt" or not sys.stdin.isatty() or not sys.stdout.isatty():
        return False
    try:
        import ctypes

        get_async_key_state = ctypes.windll.user32.GetAsyncKeyState
        get_async_key_state.argtypes = (ctypes.c_int,)
        get_async_key_state.restype = ctypes.c_short
    except (AttributeError, OSError):
        return False

    # Clear only GetAsyncKeyState's transition bit; console input is untouched.
    get_async_key_state(VK_F2)
    deadline = time.monotonic() + max(0.0, timeout)
    while time.monotonic() < deadline:
        if get_async_key_state(VK_F2) & 0x8001:
            return True
        time.sleep(0.05)
    return False


def main() -> int:
    print("Memory Matrix")
    print("Press F2 for Maintenance Menu")
    if maintenance_requested():
        memory_service.menu()
    else:
        started = memory_service.resident(False)
        if started is False:
            print("The Memory Matrix resident is already active.")
            print("Opening Maintenance; writer actions remain protected by the shared lock.")
            memory_service.menu()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
