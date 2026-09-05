#!/usr/bin/env python3
"""Build the local Chinook SQLite database from its vendored SQL fixture."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import sqlite3
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data" / "chinook"
DEFAULT_OUTPUT = DATA_DIR / "chinook.db"


def _verified_source() -> str:
    provenance = json.loads((DATA_DIR / "provenance.json").read_text(encoding="utf-8"))
    compressed = (DATA_DIR / provenance["compressed_file"]).read_bytes()
    compressed_hash = hashlib.sha256(compressed).hexdigest()
    if compressed_hash != provenance["compressed_sha256"]:
        raise ValueError("compressed Chinook fixture failed its SHA-256 check")

    source = gzip.decompress(compressed)
    source_hash = hashlib.sha256(source).hexdigest()
    if source_hash != provenance["source_sha256"]:
        raise ValueError("decompressed Chinook SQL failed its SHA-256 check")
    return source.decode("utf-8")


def build_database(output: Path, *, force: bool = False) -> Path:
    """Build Chinook at *output* from the pinned offline fixture.

    A complete database is built and checked in a sibling temporary file before
    the destination is touched. Existing files require an explicit ``force``.
    """
    output = Path(output).expanduser().resolve()
    if output.exists() and not force:
        raise FileExistsError(f"database already exists: {output}")

    sql = _verified_source()
    output.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        prefix=f".{output.name}.", suffix=".tmp", dir=output.parent, delete=False
    )
    temporary = Path(handle.name)
    handle.close()
    try:
        with sqlite3.connect(temporary) as connection:
            connection.executescript(sql)
            if connection.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise RuntimeError("new Chinook database failed SQLite quick_check")
            fk_errors = connection.execute("PRAGMA foreign_key_check").fetchall()
            if fk_errors:
                raise RuntimeError(f"new Chinook database has foreign-key errors: {fk_errors[:3]}")
        os.replace(temporary, output)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return output


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build Chinook from the repository's pinned, offline SQL fixture."
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--force", action="store_true", help="atomically replace an existing output file"
    )
    args = parser.parse_args(argv)
    output = build_database(args.output, force=args.force)
    print(f"built {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
