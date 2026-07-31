#!/usr/bin/env python3
#
# SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
"""Collect seed inputs for a fuzz target from existing test fixtures.

Gathers candidate files from one or more source directories, deduplicates by
content hash, applies a size cap, and copies them into a corpus directory.

Usage:
    corpus_seed.py --source testdata --source conformance \
        --out fuzz/corpus/my_target --max-bytes 65536

Only the standard library is used.
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
from pathlib import Path

BINARY_EXTS = {
    ".bin", ".dat", ".raw", ".pb", ".proto", ".msgpack",
    ".bson", ".cbor", ".gz", ".zip", ".tar", ".png", ".jpg",
    ".jpeg", ".gif", ".bmp", ".webp", ".wav", ".mp3", ".mp4",
}

TEXT_EXTS = {
    ".json", ".yaml", ".yml", ".toml", ".xml", ".csv", ".tsv",
    ".txt", ".log", ".html", ".htm", ".css", ".js", ".ts",
    ".py", ".go", ".rs", ".c", ".h", ".cfg", ".ini", ".conf",
}

SKIP_DIRS = {
    ".git", ".venv", "venv", "node_modules", "target", "dist",
    "build", "__pycache__", "mutants", ".mypy_cache",
    ".pytest_cache", ".ruff_cache", "vendor", "obj", "bin",
    "fuzz", ".fuzz", "__fuzz__",
}


def is_likely_corpus_file(path: Path, max_bytes: int) -> bool:
    if not path.is_file():
        return False
    if path.stat().st_size > max_bytes:
        return False
    if path.stat().st_size == 0:
        return False
    ext = path.suffix.lower()
    return ext in BINARY_EXTS or ext in TEXT_EXTS or not ext


def collect(source: Path, max_bytes: int) -> list[Path]:
    if not source.is_dir():
        print(f"warning: source dir does not exist: {source}", file=sys.stderr)
        return []
    files: list[Path] = []
    for path in source.rglob("*"):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if is_likely_corpus_file(path, max_bytes):
            files.append(path)
    return files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="corpus_seed.py",
        description="Collect and deduplicate seed inputs for a fuzz corpus.",
    )
    parser.add_argument("--source", action="append", dest="sources", default=[], type=Path, required=True)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--max-bytes", type=int, default=65536)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    seen: set[str] = set()
    collected: list[tuple[Path, str]] = []

    for source in args.sources:
        for path in collect(source, args.max_bytes):
            content = path.read_bytes()
            digest = hashlib.sha256(content).hexdigest()
            if digest in seen:
                continue
            seen.add(digest)
            collected.append((path, digest))

    if args.dry_run:
        for path, digest in collected:
            print(f"{digest[:16]}  {path.stat().st_size:>8}  {path}")
        print(f"\n{len(collected)} unique seeds, {len(seen)} total seen", file=sys.stderr)
        return 0

    args.out.mkdir(parents=True, exist_ok=True)
    written = 0
    for path, digest in collected:
        dest = args.out / f"seed-{digest[:16]}{path.suffix}"
        if not dest.exists():
            shutil.copy2(path, dest)
            written += 1

    print(
        f"corpus: {written} seeds written ({len(collected)} unique) to {args.out}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
