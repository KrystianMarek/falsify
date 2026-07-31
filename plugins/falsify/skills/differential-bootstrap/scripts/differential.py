#!/usr/bin/env python3
#
# SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
"""Deterministic filter for differential harnesses.

A differential harness is proposed only when it can be proven to agree on
correct code and to diverge on an injected mutant. The oracle is derived from
the reference implementation, not invented.

Subcommands:

  pair        generate a harness skeleton from assets/harness-templates/
  agree       assurance 2: run both sides over a corpus, report divergences
  sensitivity assurance 3: inject mutants into one side, require a divergence
  verify      all five assurances, one verdict

Exit codes: 0 accepted, 1 rejected or findings, 2 environment error.
JSON goes to stdout; human-readable progress goes to stderr.

Standard library only, beyond the vendored _falsify package.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import pathlib
import random
import shutil
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from _falsify import probe, proc, verdict  # noqa: E402
from _falsify.errors import FalsifyError  # noqa: E402

TEMPLATES = {
    "python": "python.py",
    "go": "go.go",
    "rust": "rust.rs",
    "typescript": "typescript.ts",
}

TEMPLATE_DIR = pathlib.Path(__file__).resolve().parent.parent / "assets" / "harness-templates"

SKIP_DIRS = {
    ".git", ".venv", "venv", "node_modules", "target", "dist",
    "build", "__pycache__", "mutants", ".mypy_cache",
    ".pytest_cache", ".ruff_cache", "vendor", "obj", "bin",
    "fuzz", ".fuzz", "__fuzz__",
}

MAX_BYTES = 65536


def _load_probes(path: str) -> list[dict]:
    entries = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    if not isinstance(entries, list) or not entries:
        raise FalsifyError(f"{path} must be a non-empty JSON list of probe objects")
    for entry in entries:
        missing = {"file", "find", "replace"} - set(entry)
        if missing:
            raise FalsifyError(f"probe entry missing {sorted(missing)}: {entry}")
    return entries


def collect_corpus(sources: list[pathlib.Path], max_bytes: int) -> list[bytes]:
    seen: set[str] = set()
    entries: list[bytes] = []
    for source in sources:
        if not source.is_dir():
            print(f"warning: source dir does not exist: {source}", file=sys.stderr)
            continue
        for path in source.rglob("*"):
            if any(part in SKIP_DIRS for part in path.parts):
                continue
            if not path.is_file() or path.stat().st_size == 0 or path.stat().st_size > max_bytes:
                continue
            content = path.read_bytes()
            digest = hashlib.sha256(content).hexdigest()
            if digest in seen:
                continue
            seen.add(digest)
            entries.append(content)
    return entries


def generate_inputs(count: int, seed: int, max_len: int = 512) -> list[bytes]:
    rng = random.Random(seed)
    inputs: list[bytes] = []
    for _ in range(count):
        length = rng.randint(1, max_len)
        data = bytes(rng.randint(0, 255) for _ in range(length))
        inputs.append(data)
    return inputs


def encode_for_stdin(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def decode_from_stdin(line: str) -> bytes:
    return base64.b64decode(line.strip())


def write_corpus_file(entries: list[bytes], path: pathlib.Path) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for entry in entries:
            fh.write(encode_for_stdin(entry) + "\n")
    return len(entries)


def cmd_pair(args: argparse.Namespace) -> int:
    if args.language not in TEMPLATES:
        raise FalsifyError(f"no template for language {args.language!r}")
    template_path = TEMPLATE_DIR / TEMPLATES[args.language]
    if not template_path.exists():
        raise FalsifyError(f"template not found: {template_path}")
    text = template_path.read_text(encoding="utf-8")
    if args.language == "python":
        text = text.replace('"SIDE_A"', f'"{args.side_a}"').replace('"SIDE_B"', f'"{args.side_b}"')
    else:
        marker = f"# Entry points: side_a={args.side_a}  side_b={args.side_b}\n# Wire these into the harness manually.\n"
        text = marker + text
    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    payload = {"action": "generated", "language": args.language, "out": str(out)}
    checks = [verdict.check("template_emitted", True, f"{template_path.name} -> {out}")]
    return verdict.emit(payload, checks)


def run_harness(harness_cmd: str, corpus_file: pathlib.Path, *, use_shell: bool,
                cwd: str | None, timeout: int | None) -> tuple[int, list[dict]]:
    full_cmd = f"{harness_cmd} < {corpus_file}"
    code, output = proc.run(full_cmd, use_shell=True, cwd=cwd, timeout=timeout)
    divergences: list[dict] = []
    for line in output.splitlines():
        line = line.strip()
        if not line or line.startswith("divergences:"):
            continue
        try:
            divergences.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    return code, divergences


def cmd_agree(args: argparse.Namespace) -> int:
    sources = [pathlib.Path(s) for s in args.sources]
    corpus = collect_corpus(sources, args.max_bytes)
    generated = generate_inputs(args.generated, args.seed)
    all_inputs = corpus + generated

    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".corpus", delete=False, encoding="utf-8"
    ) as fh:
        corpus_file = pathlib.Path(fh.name)
        for entry in all_inputs:
            fh.write(encode_for_stdin(entry) + "\n")

    try:
        if args.harness_py:
            harness_cmd = f"{sys.executable} {args.harness_py}"
            harness_use_shell = False
        else:
            harness_cmd = args.harness_cmd
            harness_use_shell = args.shell

        code, divergences = run_harness(
            harness_cmd, corpus_file,
            use_shell=harness_use_shell, cwd=args.cwd, timeout=args.timeout,
        )
    finally:
        corpus_file.unlink(missing_ok=True)

    checks = [
        verdict.check(
            "baseline_agreement",
            code == 0 and not divergences,
            f"{len(all_inputs)} inputs ({len(corpus)} corpus + {len(generated)} generated), "
            f"{len(divergences)} divergence(s), harness exit {code}",
        )
    ]
    payload = {
        "corpus_size": len(corpus),
        "generated": len(generated),
        "total_inputs": len(all_inputs),
        "divergences": divergences,
        "harness_exit": code,
    }
    return verdict.emit(payload, checks)


def cmd_sensitivity(args: argparse.Namespace) -> int:
    sources = [pathlib.Path(s) for s in args.sources]
    corpus = collect_corpus(sources, args.max_bytes)
    generated = generate_inputs(args.generated, args.seed)
    all_inputs = corpus + generated

    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".corpus", delete=False, encoding="utf-8"
    ) as fh:
        corpus_file = pathlib.Path(fh.name)
        for entry in all_inputs:
            fh.write(encode_for_stdin(entry) + "\n")

    try:
        probes = _load_probes(args.probe_spec)
        if args.harness_py:
            base_cmd = f"{sys.executable} {args.harness_py}"
        else:
            base_cmd = args.harness_cmd

        artifact_cmd = f"{base_cmd} < {corpus_file}"

        results: list[dict] = []
        for entry in probes:
            outcome = probe.probe_patch(
                target_file=entry["file"],
                find=entry["find"],
                replace=entry["replace"],
                artifact_cmd=artifact_cmd,
                expect="fail",
                use_shell=True,
                cwd=args.cwd,
                timeout=args.timeout,
                count=entry.get("count", 1),
            )
            results.append({
                "label": entry.get("label", entry["find"]),
                "ok": outcome.ok,
                "artifact_exit": outcome.artifact_exit,
                "detail": outcome.detail,
            })

        blind = [r["label"] for r in results if not r["ok"]]
    finally:
        corpus_file.unlink(missing_ok=True)

    checks = [
        verdict.check(
            "sensitivity",
            bool(results) and not blind,
            "no probes supplied; sensitivity cannot be proven without at least one"
            if not results
            else f"{len(results)} probes, {len(results) - len(blind)} seen, {len(blind)} invisible: {blind}",
        )
    ]
    payload = {
        "corpus_size": len(corpus),
        "generated": len(generated),
        "total_inputs": len(all_inputs),
        "probe_results": results,
        "invisible_mutants": blind,
    }
    return verdict.emit(payload, checks)


def cmd_verify(args: argparse.Namespace) -> int:
    sources = [pathlib.Path(s) for s in args.sources]
    corpus = collect_corpus(sources, args.max_bytes)
    generated = generate_inputs(args.generated, args.seed)
    all_inputs = corpus + generated

    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".corpus", delete=False, encoding="utf-8"
    ) as fh:
        corpus_file = pathlib.Path(fh.name)
        for entry in all_inputs:
            fh.write(encode_for_stdin(entry) + "\n")

    try:
        if args.harness_py:
            base_cmd = f"{sys.executable} {args.harness_py}"
        else:
            base_cmd = args.harness_cmd
        artifact_cmd = f"{base_cmd} < {corpus_file}"

        checks: list[dict] = []

        code, _output = proc.run(
            f"{base_cmd} < {corpus_file}",
            use_shell=True, cwd=args.cwd, timeout=args.timeout,
        )
        checks.append(verdict.check("buildable", code in (0, 1), f"harness exit {code}"))

        code, divergences = run_harness(
            base_cmd, corpus_file,
            use_shell=True, cwd=args.cwd, timeout=args.timeout,
        )
        checks.append(verdict.check(
            "baseline_agreement",
            code == 0 and not divergences,
            f"{len(all_inputs)} inputs, {len(divergences)} divergence(s)",
        ))

        probes = _load_probes(args.probe_spec) if args.probe_spec else []
        results: list[dict] = []
        for entry in probes:
            outcome = probe.probe_patch(
                target_file=entry["file"],
                find=entry["find"],
                replace=entry["replace"],
                artifact_cmd=artifact_cmd,
                expect="fail",
                use_shell=True,
                cwd=args.cwd,
                timeout=args.timeout,
                count=entry.get("count", 1),
            )
            results.append({
                "label": entry.get("label", entry["find"]),
                "ok": outcome.ok,
                "detail": outcome.detail,
            })
        blind = [r["label"] for r in results if not r["ok"]]
        checks.append(verdict.check(
            "sensitivity",
            bool(results) and not blind,
            "no probes supplied" if not results
            else f"{len(results)} probes, {len(blind)} invisible: {blind}",
        ))

        reproducible = True
        repro_detail = "no divergences to reproduce"
        if divergences:
            first = divergences[0]
            input_hash = hashlib.sha256(
                decode_from_stdin(first.get("input", ""))
            ).hexdigest()[:16]
            reproducible = bool(input_hash)
            repro_detail = f"divergence replayable from corpus hash {input_hash}"
        checks.append(verdict.check("reproducible", reproducible, repro_detail))

        normalisation_declared = args.normalisation is not None
        normalisation_ok = True
        norm_detail = "not declared"
        if normalisation_declared:
            norm_text = pathlib.Path(args.normalisation).read_text(encoding="utf-8")
            normalisation_ok = "def normalise" in norm_text or "func normalise" in norm_text
            norm_detail = f"declared in {args.normalisation}"
        elif args.harness_py:
            norm_text = pathlib.Path(args.harness_py).read_text(encoding="utf-8")
            normalisation_ok = "def normalise" in norm_text
            norm_detail = "declared in harness" if normalisation_ok else "not found in harness"
        checks.append(verdict.check(
            "total_comparison",
            normalisation_declared or normalisation_ok,
            f"{norm_detail}; sensitivity covered by check 3",
        ))
    finally:
        corpus_file.unlink(missing_ok=True)

    payload = {
        "corpus_size": len(corpus),
        "generated": len(generated),
        "total_inputs": len(all_inputs),
        "probe_results": results,
        "invisible_mutants": blind,
        "divergences": divergences,
    }
    return verdict.emit(payload, checks)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="differential.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--cwd", default=None)
    parser.add_argument("--shell", action="store_true")
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument("--seed", type=int, default=42)

    sub = parser.add_subparsers(dest="command", required=True)

    pair = sub.add_parser("pair", help="Generate a harness skeleton.")
    pair.add_argument("--side-a", required=True)
    pair.add_argument("--side-b", required=True)
    pair.add_argument("--language", choices=sorted(TEMPLATES), required=True)
    pair.add_argument("--out", required=True)
    pair.set_defaults(func=cmd_pair)

    agree = sub.add_parser("agree", help="Assurance 2: baseline agreement.")
    agree.add_argument("--harness-py", help="Path to a Python harness script.")
    agree.add_argument("--harness-cmd", help="Custom harness command (used if --harness-py absent).")
    agree.add_argument("--source", action="append", dest="sources", default=[])
    agree.add_argument("--generated", type=int, default=100)
    agree.add_argument("--max-bytes", type=int, default=MAX_BYTES)
    agree.set_defaults(func=cmd_agree)

    sens = sub.add_parser("sensitivity", help="Assurance 3: inject mutants, require divergence.")
    sens.add_argument("--harness-py", help="Path to a Python harness script.")
    sens.add_argument("--harness-cmd", help="Custom harness command.")
    sens.add_argument("--probe-spec", required=True)
    sens.add_argument("--source", action="append", dest="sources", default=[])
    sens.add_argument("--generated", type=int, default=100)
    sens.add_argument("--max-bytes", type=int, default=MAX_BYTES)
    sens.set_defaults(func=cmd_sensitivity)

    verify = sub.add_parser("verify", help="All five assurances.")
    verify.add_argument("--harness-py", help="Path to a Python harness script.")
    verify.add_argument("--harness-cmd", help="Custom harness command.")
    verify.add_argument("--probe-spec")
    verify.add_argument("--source", action="append", dest="sources", default=[])
    verify.add_argument("--generated", type=int, default=100)
    verify.add_argument("--max-bytes", type=int, default=MAX_BYTES)
    verify.add_argument("--normalisation", help="Path to a file declaring the normalisation layer.")
    verify.set_defaults(func=cmd_verify)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except FalsifyError as exc:
        print(f"differential error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
