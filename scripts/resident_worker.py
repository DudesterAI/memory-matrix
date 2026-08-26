from __future__ import annotations

import argparse
import os
from pathlib import Path

import common
import memory_service
from tray_ipc import NamedEvent, resident_stop_event_name


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--stop-event")
    args = parser.parse_args(argv)
    config_path = Path(args.config).resolve(strict=False)
    common.CONFIG_PATH = config_path
    event_name = args.stop_event or resident_stop_event_name(config_path)

    try:
        event = NamedEvent(event_name)
    except OSError as exc:
        print(f"Resident control event is unavailable: {exc}")
        return 3
    try:
        started = memory_service.resident(
            False,
            stop_requested=event.is_set,
            poll_wait=event.wait,
        )
        return 0 if started else 2
    finally:
        event.close()


if __name__ == "__main__":
    raise SystemExit(main())
