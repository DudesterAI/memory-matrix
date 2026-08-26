from __future__ import annotations

import re
from pathlib import Path

from common import _ensure_schema
from writer_lock import writer_ownership


class DerivedMemoryDeletionError(RuntimeError):
    pass


def _matching_generation_artifacts(configured_path):
    configured_path = Path(configured_path)
    parent = configured_path.parent
    if not parent.exists():
        return set()
    stem = re.escape(configured_path.stem)
    suffix = re.escape(configured_path.suffix)
    final = re.compile(rf"^{stem}\.[0-9a-f]{{32}}{suffix}$")
    temporary = re.compile(
        rf"^\.{stem}\.[0-9a-f]{{32}}{suffix}\.[0-9a-f]{{32}}\.tmp$"
    )
    return {
        path
        for path in parent.iterdir()
        if path.is_file()
        and (final.fullmatch(path.name) or temporary.fullmatch(path.name))
    }


def _derived_memory_targets(cfg):
    db = Path(cfg["db_path"])
    index = Path(cfg["faiss_index_path"])
    ids = Path(cfg["faiss_ids_path"])
    manifest = Path(cfg["faiss_manifest_path"])
    targets = {
        db,
        Path(str(db) + "-wal"),
        Path(str(db) + "-shm"),
        index,
        ids,
        manifest,
    }
    targets.update(_matching_generation_artifacts(index))
    targets.update(_matching_generation_artifacts(ids))
    manifest_temp = re.compile(
        rf"^\.{re.escape(manifest.name)}\.[0-9a-f]{{32}}\.tmp$"
    )
    if manifest.parent.exists():
        targets.update(
            path
            for path in manifest.parent.iterdir()
            if path.is_file() and manifest_temp.fullmatch(path.name)
        )
    return targets


def _remove_derived_file(path):
    path.unlink()


def _delete_all_derived_memory(cfg):
    failures = []
    for path in sorted(
        _derived_memory_targets(cfg), key=lambda value: str(value).lower()
    ):
        try:
            _remove_derived_file(path)
            print("Deleted:", path)
        except FileNotFoundError:
            pass
        except Exception as exc:
            failures.append(f"{path}: {type(exc).__name__}: {exc}")
    try:
        remaining = [path for path in _derived_memory_targets(cfg) if path.exists()]
        failures.extend(
            f"{path}: still exists after deletion attempt" for path in remaining
        )
    except Exception as exc:
        failures.append(
            "could not verify derived-artifact deletion: "
            f"{type(exc).__name__}: {exc}"
        )
    if failures:
        raise DerivedMemoryDeletionError("; ".join(failures))


def reset_derived_memory(cfg, recreate=True):
    """Delete every recognized derived artifact and optionally recreate SQLite."""
    with writer_ownership(cfg["db_path"]):
        _delete_all_derived_memory(cfg)
        if recreate:
            _ensure_schema(cfg)
            print("Empty memory recreated.")
    return True
