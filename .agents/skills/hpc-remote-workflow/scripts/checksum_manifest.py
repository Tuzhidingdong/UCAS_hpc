#!/usr/bin/env python3
"""Create a JSON SHA-256 manifest for explicitly selected local files."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Hash explicitly named files; directories are not traversed."
    )
    parser.add_argument("files", nargs="+", help="Files to hash")
    args = parser.parse_args()

    records: list[dict[str, Any]] = []
    failures: list[str] = []

    for raw_path in args.files:
        path = Path(raw_path).expanduser()
        if not path.exists():
            failures.append(f"Missing: {raw_path}")
            continue
        if not path.is_file():
            failures.append(f"Not a regular file (directories are not traversed): {raw_path}")
            continue
        try:
            stat = path.stat()
            records.append(
                {
                    "path": str(path.resolve()),
                    "size_bytes": stat.st_size,
                    "sha256": sha256_file(path),
                }
            )
        except OSError as exc:
            failures.append(f"Cannot read {raw_path}: {exc}")

    print(json.dumps({"files": records, "errors": failures}, indent=2))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
