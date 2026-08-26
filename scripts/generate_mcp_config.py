from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from installed_mcp import installed_mcp_document


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser()
    parser.add_argument("--app-dir", default=str(root))
    parser.add_argument(
        "--config",
        default=os.environ.get(
            "MEMORY_MATRIX_CONFIG_PATH",
            str(
                Path(os.environ.get("LOCALAPPDATA", Path.home()))
                / "Memory Matrix"
                / "config.json"
            ),
        ),
    )
    args = parser.parse_args()
    print(
        json.dumps(
            installed_mcp_document(Path(args.app_dir), Path(args.config)), indent=2
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
