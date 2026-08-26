from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

from lmstudio_parser import conversation_files


class SourceDirectoryUnavailable(RuntimeError):
    pass


def conversation_snapshot(folder: Path) -> dict[str, tuple[int, int]]:
    """Return source versions only after a complete, readable directory scan."""
    folder = Path(folder)
    try:
        if not folder.exists():
            raise OSError("directory does not exist")
        if not folder.is_dir():
            raise OSError("configured path is not a directory")

        def fail_walk(error):
            raise error

        for _root, _directories, _files in os.walk(folder, onerror=fail_walk):
            pass
        result = {}
        for path in conversation_files(folder):
            state = path.stat()
            result[str(path)] = (state.st_mtime_ns, state.st_size)
        if not folder.is_dir():
            raise OSError("directory became unavailable during scan")
        return result
    except OSError as exc:
        raise SourceDirectoryUnavailable(
            f"conversation directory is unavailable: {folder} ({exc})"
        ) from exc


def source_timestamp_range(
    snapshot: dict[str, tuple[int, int]],
) -> tuple[str | None, str | None]:
    if not snapshot:
        return None, None
    timestamps = [version[0] for version in snapshot.values()]

    def display(value: int) -> str:
        return datetime.fromtimestamp(value / 1_000_000_000, timezone.utc).isoformat()

    return display(min(timestamps)), display(max(timestamps))
