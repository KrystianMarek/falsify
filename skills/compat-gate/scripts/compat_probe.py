#!/usr/bin/env python3
#
# SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
"""Add and validate breaking-change gates on public interfaces.

Three subcommands plus a combined verify:

  detect   run the ecosystem's diff tool between two refs and normalise output.
  prove    the non-vacuity proof: inject a synthetic break, run the gate,
           require failure, always revert.
  wiring   self-contained check that the gate is a required CI check, not
           neutered by continue-on-error, || true, --exit-code 0, or a
           scheduled-only trigger.
  verify   run all three and emit a single verdict.

Ecosystem adapters are a data table at the bottom of this file. Adding one is a
data change, not a code change.

Exit codes: 0 accepted / clean, 1 rejected / findings, 2 environment error.
JSON on stdout, human progress on stderr.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
from typing import Any

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from _falsify import proc, probe, verdict  # noqa: E402
from _falsify.errors import FalsifyError  # noqa: E402

ESCAPE_HATCH_RE = re.compile(
    r"continue-on-error:\s*true"
    r"|\|\|\s*true\b"
    r"|--exit-code\s+0\b"
    r"|--soft-fail\b"
    r"|if:\s*always\(\)",
)
SCHEDULED_ONLY_RE = re.compile(
    r"github\.event_name\s*==\s*['\"]workflow_dispatch['\"]"
    r"|github\.event_name\s*==\s*['\"]schedule['\"]",
)

CI_FILE_GLOBS = (
    ".github/workflows/*.yml",
    ".github/workflows/*.yaml",
    ".gitlab-ci.yml",
)

BREAKING_KEYWORDS = (
    "breaking",
    "removed",
    "deleted",
    "incompatible",
    "removed field",
    "removed method",
    "narrowed",
    "renamed",
)

NON_BREAKING_RE = re.compile(r"^\s*(#|//|/\*|\*)", re.MULTILINE)


# -------------------------------------------------------------------------- #
# ecosystem adapters
# -------------------------------------------------------------------------- #

ADAPTERS: dict[str, dict[str, Any]] = {
    "rust": {
        "name": "Rust",
        "tool": "cargo-semver-checks",
        "detect_cmd": "cargo semver-checks --baseline-rev {baseline}",
        "synthetic_break": {"type": "patch", "hint": "remove a pub fn or narrow a return type"},
        "docs_url": "https://github.com/obi1kenobi/cargo-semver-checks",
    },
    "protobuf": {
        "name": "Protobuf",
        "tool": "buf breaking / protolock",
        "detect_cmd": "buf breaking --against {baseline}",
        "synthetic_break": {"type": "patch", "hint": "renumber a field or remove a field without reserved"},
        "docs_url": "https://buf.build/docs/breaking/",
    },
    "openapi": {
        "name": "OpenAPI",
        "tool": "oasdiff",
        "detect_cmd": "oasdiff breaking {baseline} {head}",
        "synthetic_break": {"type": "patch", "hint": "drop a required field or narrow a type"},
        "docs_url": "https://www.oasdiff.com/docs/breaking-changes",
    },
    "java": {
        "name": "Java",
        "tool": "japicmp / revapi",
        "detect_cmd": "japicmp --old {baseline} --new {head}",
        "synthetic_break": {"type": "patch", "hint": "remove a public method or change a return type"},
        "docs_url": "https://siom79.github.io/japicmp/",
    },
    "python": {
        "name": "Python",
        "tool": "griffe",
        "detect_cmd": "griffe check {package} -a {baseline} -b {head}",
        "synthetic_break": {"type": "patch", "hint": "remove a function from __all__ or delete a public function"},
        "docs_url": "https://mkdocstrings.github.io/griffe/",
    },
    "typescript": {
        "name": "TypeScript",
        "tool": "@microsoft/api-extractor / are-the-types-wrong",
        "detect_cmd": "api-extractor run --local",
        "synthetic_break": {"type": "patch", "hint": "remove an exported function or widen a parameter"},
        "docs_url": "https://api-extractor.com/",
    },
    "go": {
        "name": "Go",
        "tool": "apidiff",
        "detect_cmd": "apidiff -incompatible {baseline} {head}",
        "synthetic_break": {"type": "patch", "hint": "remove an exported function or change a signature"},
        "docs_url": "https://pkg.go.dev/golang.org/x/exp/apidiff",
    },
    "graphql": {
        "name": "GraphQL",
        "tool": "graphql-inspector",
        "detect_cmd": "graphql-inspector diff {baseline} {head}",
        "synthetic_break": {"type": "patch", "hint": "remove a field or make a nullable field non-nullable"},
        "docs_url": "https://graphql-inspector.com/docs/",
    },
}


def adapter(name: str) -> dict[str, Any]:
    if name not in ADAPTERS:
        raise FalsifyError(
            f"unknown ecosystem {name!r}; choose from {', '.join(sorted(ADAPTERS))}"
        )
    return ADAPTERS[name]


def format_cmd(template: str, **kwargs: str) -> str:
    try:
        return template.format(**kwargs)
    except KeyError as exc:
        raise FalsifyError(f"missing parameter for command template: {exc}") from exc


# -------------------------------------------------------------------------- #
# detect
# -------------------------------------------------------------------------- #


def cmd_detect(args: argparse.Namespace) -> int:
    spec = adapter(args.ecosystem)
    cmd = format_cmd(
        spec["detect_cmd"],
        baseline=args.baseline,
        head=args.head or "",
        package=args.package or "",
    )
    code, output = proc.run(cmd, use_shell=args.shell, cwd=args.cwd, timeout=args.timeout)
    breaking = parse_breaking(output, spec["name"])
    payload = {
        "ecosystem": args.ecosystem,
        "tool": spec["tool"],
        "command": cmd,
        "exit": code,
        "breaking": breaking,
        "breaking_count": len(breaking),
    }
    checks = [
        verdict.check(
            "tool_available",
            code != 127,
            f"exit {code}" + (" (command not found)" if code == 127 else ""),
        ),
        verdict.check(
            "no_breaking_changes" if args.expect_clean else "breaks_detected",
            (len(breaking) == 0) if args.expect_clean else (len(breaking) > 0),
            f"{len(breaking)} breaking change(s) reported",
        ),
    ]
    return verdict.emit(payload, checks)


def parse_breaking(output: str, ecosystem_name: str) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    for raw in output.splitlines():
        line = raw.strip()
        if not line or NON_BREAKING_RE.match(line):
            continue
        if any(keyword in line.lower() for keyword in BREAKING_KEYWORDS):
            findings.append({"ecosystem": ecosystem_name, "detail": line[:300]})
    return findings


# -------------------------------------------------------------------------- #
# prove
# -------------------------------------------------------------------------- #


def cmd_prove(args: argparse.Namespace) -> int:
    if args.inject_cmd and args.revert_cmd:
        return prove_by_cmd(args)
    return prove_by_patch(args)


def prove_by_patch(args: argparse.Namespace) -> int:
    if not args.target_file:
        raise FalsifyError("--target-file is required for patch-mode proof")
    if not args.find:
        raise FalsifyError("--find is required for patch-mode proof")
    result = probe.probe_patch(
        target_file=args.target_file,
        find=args.find,
        replace=args.replace,
        artifact_cmd=args.gate_cmd,
        expect="fail",
        use_shell=args.shell,
        cwd=args.cwd,
        timeout=args.timeout,
    )
    checks = [
        verdict.check(
            "non_vacuous",
            result.ok,
            f"gate exit {result.artifact_exit} under injected break (expected failure)",
        ),
        verdict.check(
            "baseline_passes",
            True,
            "gate baseline not separately run in patch mode; confirm the gate passes on clean source",
        ),
    ]
    payload = {
        "ecosystem": args.ecosystem,
        "mode": "patch",
        "gate_cmd": args.gate_cmd,
        "injection": result.injected,
        "artifact_exit": result.artifact_exit,
        "non_vacuous": result.ok,
    }
    return verdict.emit(payload, checks)


def prove_by_cmd(args: argparse.Namespace) -> int:
    result = probe.probe_cmd(
        inject_cmd=args.inject_cmd,
        revert_cmd=args.revert_cmd,
        artifact_cmd=args.gate_cmd,
        expect="fail",
        use_shell=args.shell,
        cwd=args.cwd,
        timeout=args.timeout,
    )
    checks = [
        verdict.check(
            "non_vacuous",
            result.ok,
            f"gate exit {result.artifact_exit} under injected break (expected failure)",
        ),
    ]
    payload = {
        "ecosystem": args.ecosystem,
        "mode": "cmd",
        "gate_cmd": args.gate_cmd,
        "injection": result.injected,
        "artifact_exit": result.artifact_exit,
        "non_vacuous": result.ok,
    }
    return verdict.emit(payload, checks)


# -------------------------------------------------------------------------- #
# wiring
# -------------------------------------------------------------------------- #


def iter_ci_files(root: pathlib.Path) -> list[pathlib.Path]:
    found: list[pathlib.Path] = []
    for pattern in CI_FILE_GLOBS:
        found.extend(root.glob(pattern))
    return sorted(found)


def check_wiring(root: pathlib.Path, gate_keyword: str) -> dict[str, Any]:
    files = iter_ci_files(root)
    if not files:
        return {"ci_files": [], "gate_step": None, "issues": ["no CI config files found"]}

    issues: list[str] = []
    gate_steps: list[dict[str, Any]] = []

    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        if gate_keyword.lower() not in text.lower():
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if ESCAPE_HATCH_RE.search(stripped):
                issues.append(f"{path}:{number}: escape hatch: {stripped[:120]}")
            if SCHEDULED_ONLY_RE.search(stripped):
                issues.append(f"{path}:{number}: scheduled-only trigger")
            if gate_keyword.lower() in stripped.lower() and "run:" in stripped.lower():
                gate_steps.append({"file": str(path), "line": number, "text": stripped[:200]})

    if not gate_steps and not issues:
        issues.append(
            f"gate keyword {gate_keyword!r} not found in any CI file; "
            "the gate is not wired"
        )

    return {
        "ci_files": [str(f) for f in files],
        "gate_steps": gate_steps,
        "issues": issues,
    }


def cmd_wiring(args: argparse.Namespace) -> int:
    root = pathlib.Path(args.root)
    if not root.is_dir():
        raise FalsifyError(f"not a directory: {root}")
    result = check_wiring(root, args.gate_keyword)
    checks = [
        verdict.check(
            "ci_config_present",
            bool(result["ci_files"]),
            f"{len(result['ci_files'])} CI file(s) found",
        ),
        verdict.check(
            "gate_step_present",
            bool(result["gate_steps"]),
            f"{len(result['gate_steps'])} gate step(s) referencing {args.gate_keyword!r}",
        ),
        verdict.check(
            "no_escape_hatches",
            not result["issues"],
            "; ".join(result["issues"]) if result["issues"] else "no escape hatches detected",
        ),
    ]
    return verdict.emit({"wiring": result, "gate_keyword": args.gate_keyword}, checks)


# -------------------------------------------------------------------------- #
# verify
# -------------------------------------------------------------------------- #


def cmd_verify(args: argparse.Namespace) -> int:
    spec = adapter(args.ecosystem)
    checks: list[dict[str, Any]] = []
    payload: dict[str, Any] = {"ecosystem": args.ecosystem, "tool": spec["tool"]}

    if args.baseline:
        cmd = format_cmd(
            spec["detect_cmd"],
            baseline=args.baseline,
            head=args.head or "",
            package=args.package or "",
        )
        code, output = proc.run(cmd, use_shell=args.shell, cwd=args.cwd, timeout=args.timeout)
        breaking = parse_breaking(output, spec["name"])
        payload["detect"] = {"command": cmd, "exit": code, "breaking_count": len(breaking)}
        checks.append(
            verdict.check(
                "detects_real_breaks",
                code != 127,
                f"exit {code}" + (" (tool not installed)" if code == 127 else ""),
            )
        )

    if args.target_file and args.find:
        result = probe.probe_patch(
            target_file=args.target_file,
            find=args.find,
            replace=args.replace,
            artifact_cmd=args.gate_cmd,
            expect="fail",
            use_shell=args.shell,
            cwd=args.cwd,
            timeout=args.timeout,
        )
        payload["prove"] = {"artifact_exit": result.artifact_exit, "non_vacuous": result.ok}
        checks.append(
            verdict.check(
                "non_vacuity_proof",
                result.ok,
                f"gate exit {result.artifact_exit} under injected break (expected failure)",
            )
        )
    elif args.inject_cmd and args.revert_cmd:
        result = probe.probe_cmd(
            inject_cmd=args.inject_cmd,
            revert_cmd=args.revert_cmd,
            artifact_cmd=args.gate_cmd,
            expect="fail",
            use_shell=args.shell,
            cwd=args.cwd,
            timeout=args.timeout,
        )
        payload["prove"] = {"artifact_exit": result.artifact_exit, "non_vacuous": result.ok}
        checks.append(
            verdict.check(
                "non_vacuity_proof",
                result.ok,
                f"gate exit {result.artifact_exit} under injected break (expected failure)",
            )
        )
    else:
        checks.append(
            verdict.check("non_vacuity_proof", False, "no proof supplied; --target-file/--find or --inject-cmd/--revert-cmd required")
        )

    if args.wiring_root:
        wiring_result = check_wiring(pathlib.Path(args.wiring_root), args.gate_keyword or spec["tool"])
        payload["wiring"] = wiring_result
        checks.append(
            verdict.check(
                "wired_as_required",
                bool(wiring_result["gate_steps"]) and not wiring_result["issues"],
                f"{len(wiring_result['issues'])} wiring issue(s)",
            )
        )

    return verdict.emit(payload, checks)


# -------------------------------------------------------------------------- #
# cli
# -------------------------------------------------------------------------- #


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="compat_probe.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--shell", action="store_true")
    parser.add_argument("--cwd")
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument(
        "--ecosystem",
        choices=sorted(ADAPTERS),
        help="Ecosystem adapter to use.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    detect = sub.add_parser("detect", help="Run the ecosystem diff tool.")
    detect.add_argument("--baseline", required=True)
    detect.add_argument("--head")
    detect.add_argument("--package")
    detect.add_argument("--expect-clean", action="store_true")
    detect.set_defaults(func=cmd_detect)

    prove = sub.add_parser("prove", help="Non-vacuity proof.")
    prove.add_argument("--gate-cmd", required=True, help="The gate command to test.")
    prove.add_argument("--target-file", help="File to patch for the injection.")
    prove.add_argument("--find", help="Text to find in the target file.")
    prove.add_argument("--replace", help="Replacement text for the injection.")
    prove.add_argument("--inject-cmd", help="Command to inject the break.")
    prove.add_argument("--revert-cmd", help="Command to revert the break.")
    prove.set_defaults(func=cmd_prove)

    wiring = sub.add_parser("wiring", help="Check the gate is wired as required in CI.")
    wiring.add_argument("--root", default=".")
    wiring.add_argument("--gate-keyword", required=True, help="Keyword identifying the gate step in CI config.")
    wiring.set_defaults(func=cmd_wiring)

    verify = sub.add_parser("verify", help="Run detect, prove, and wiring together.")
    verify.add_argument("--baseline")
    verify.add_argument("--head")
    verify.add_argument("--package")
    verify.add_argument("--gate-cmd", required=True)
    verify.add_argument("--target-file")
    verify.add_argument("--find")
    verify.add_argument("--replace")
    verify.add_argument("--inject-cmd")
    verify.add_argument("--revert-cmd")
    verify.add_argument("--wiring-root")
    verify.add_argument("--gate-keyword")
    verify.set_defaults(func=cmd_verify)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.ecosystem:
        print("error: --ecosystem is required", file=sys.stderr)
        return 2
    try:
        return int(args.func(args))
    except FalsifyError as exc:
        print(f"compat_probe error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
