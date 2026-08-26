from __future__ import annotations

import argparse
import ctypes
import os
import subprocess
import sys
from pathlib import Path


ACTION_LABELS = {
    "status": "Status / Configuration Check",
    "reconcile": "Ingest / Reconcile Conversations",
    "self-test": "Portable Self-Test",
    "maintenance": "Maintenance",
    "configure-mcp": "Configure / Repair MCP",
}


def action_command(app_dir: Path, config_path: Path, action: str) -> list[str]:
    app_dir = Path(app_dir).resolve(strict=False)
    config_path = Path(config_path).resolve(strict=False)
    python_executable = app_dir / "runtime" / "python.exe"
    commands = {
        "status": [
            str(python_executable),
            "-u",
            str(app_dir / "scripts" / "installed_app.py"),
            "--app-dir",
            str(app_dir),
            "--config",
            str(config_path),
            "check",
        ],
        "reconcile": [
            str(python_executable),
            "-u",
            str(app_dir / "scripts" / "memory_service.py"),
            "reconcile",
        ],
        "self-test": [
            str(python_executable),
            "-u",
            str(app_dir / "scripts" / "portable_self_test.py"),
        ],
        "maintenance": [
            str(python_executable),
            "-u",
            str(app_dir / "scripts" / "memory_service.py"),
        ],
        "configure-mcp": [
            str(python_executable),
            "-u",
            str(app_dir / "scripts" / "installed_app.py"),
            "--app-dir",
            str(app_dir),
            "--config",
            str(config_path),
            "configure-mcp",
        ],
    }
    try:
        return commands[action]
    except KeyError as exc:
        raise ValueError(f"unknown interactive action: {action}") from exc


def _set_console_title(title: str) -> None:
    if os.name != "nt":
        return
    try:
        ctypes.windll.kernel32.SetConsoleTitleW(f"Memory Matrix - {title}")
    except Exception:
        pass


def wait_for_acknowledgement() -> None:
    if os.environ.get("MEMORY_MATRIX_NO_PAUSE"):
        return
    print("\nPress any key to close this window . . .", flush=True)
    try:
        import msvcrt

        msvcrt.getwch()
    except (ImportError, OSError):
        try:
            input()
        except EOFError:
            pass


def run_action(app_dir: Path, config_path: Path, action: str) -> int:
    app_dir = Path(app_dir).resolve(strict=False)
    config_path = Path(config_path).resolve(strict=False)
    command = action_command(app_dir, config_path, action)
    missing = [path for path in (command[0], command[2]) if not Path(path).is_file()]
    if missing:
        print(f"Memory Matrix interactive action is incomplete: {missing[0]}")
        wait_for_acknowledgement()
        return 1

    environment = os.environ.copy()
    environment["MEMORY_MATRIX_CONFIG_PATH"] = str(config_path)
    label = ACTION_LABELS[action]
    _set_console_title(label)
    print(f"Memory Matrix - {label}\n", flush=True)
    try:
        completed = subprocess.run(
            command,
            cwd=app_dir,
            env=environment,
            check=False,
        )
        result = int(completed.returncode)
    except Exception as exc:
        print(f"\nAction failed: {type(exc).__name__}: {exc}")
        result = 1

    if result == 0:
        print("\nAction completed successfully.", flush=True)
    else:
        print(f"\nAction completed with exit code {result}.", flush=True)
    wait_for_acknowledgement()
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--app-dir", required=True)
    parser.add_argument("--config", required=True)
    parser.add_argument(
        "action",
        choices=("status", "reconcile", "self-test", "maintenance", "configure-mcp"),
    )
    args = parser.parse_args(argv)
    return run_action(Path(args.app_dir), Path(args.config), args.action)


if __name__ == "__main__":
    raise SystemExit(main())
