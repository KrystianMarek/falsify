#!/usr/bin/env python3
#
# SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
"""Collect evidence about a repository's declared and invoked quality gates.

This is an evidence collector, not a judge. It emits JSON describing:

  workflows     CI jobs and every shell command they run, with escape hatches
  declarations  thresholds found in tool configuration
  precommit     hook ids and their stages
  crossref      for each declaration, the CI commands that plausibly invoke it

Findings are produced by a human or an agent reading this output together with
detectors.md. Parsing is deliberately heuristic and stdlib-only, so confirm
every hit against the source file.

Usage:
    gate_inventory.py [ROOT] [--json out.json]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
try:  # tomllib: Python ≥3.11; provide a tomli fallback for older interpreters.
    import tomllib as toml_lib
except ModuleNotFoundError:
    try:
        import tomli as toml_lib  # type: ignore[no-redef]
    except ModuleNotFoundError as _exc:
        print(
            "error: gate_inventory needs tomllib (Python ≥3.11) or tomli "
            f"(https://pypi.org/project/tomli/): {_exc}",
            file=sys.stderr,
        )
        raise SystemExit(2)
from pathlib import Path
from typing import Any

SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "target",
    "dist",
    "build",
    "__pycache__",
    "mutants",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "vendor",
    "obj",
    "bin",
}

ESCAPE_HATCH_PATTERNS = [
    (re.compile(r"continue-on-error:\s*true"), "continue-on-error"),
    (re.compile(r"\|\|\s*true\b"), "|| true"),
    (re.compile(r"\bset \+e\b"), "set +e"),
    (re.compile(r"--exit-zero\b"), "--exit-zero"),
    (re.compile(r"--soft-fail\b"), "--soft-fail"),
]

CONDITIONAL_ONLY = re.compile(r"workflow_dispatch|schedule")

THRESHOLD_PATTERNS = [
    (re.compile(r"--cov-fail-under[= ](\d+)"), "coverage.fail_under", "pytest-cov"),
    (re.compile(r"fail_under\s*=\s*(\d+)"), "coverage.fail_under", "coverage.py"),
    (re.compile(r"--fail-under[= ](\d+)"), "coverage.fail_under", "generic"),
    (re.compile(r"--min-mutation-score[= ]([\d.]+)"), "mutation.min_score", "mutation gate"),
    (re.compile(r"--threshold-efficacy[= ]([\d.]+)"), "mutation.min_score", "gremlins"),
    (re.compile(r"break\s*:\s*([\d.]+)"), "mutation.min_score", "stryker"),
    (re.compile(r"COVER_THRESHOLD\s*\??=\s*([\d.]+)"), "coverage.threshold", "make"),
    (re.compile(r"--max-lines[= ](\d+)"), "loc.max_lines", "max-loc gate"),
    (re.compile(r"--fail-uncovered-lines[= ](\d+)"), "coverage.uncovered_allowed", "llvm-cov"),
    (re.compile(r"--max-absolute[= ](\w+)"), "complexity.max_absolute", "xenon"),
    (re.compile(r"--max-modules[= ](\w+)"), "complexity.max_modules", "xenon"),
    (re.compile(r"min_confidence\s*=\s*(\d+)"), "deadcode.min_confidence", "vulture"),
    (re.compile(r"tolerance_multiplier\"?\s*:\s*([\d.]+)"), "perf.tolerance", "perf baseline"),
    (
        re.compile(r"\b(lines|branches|functions|statements)\s*:\s*(\d+)"),
        "coverage.threshold",
        "js runner",
    ),
]

INVOCATION_TOKENS = {
    "coverage.fail_under": ["pytest", "coverage", "--cov", "nox", "tox"],
    "coverage.threshold": ["test:coverage", "--coverage", "coverage", "cover", "llvm-cov"],
    "coverage.uncovered_allowed": ["llvm-cov"],
    "mutation.min_score": ["mutmut", "mutation", "gremlins", "stryker", "mutants", "pitest"],
    "loc.max_lines": ["check_max_loc", "max-loc", "max_loc"],
    "complexity.max_absolute": ["xenon"],
    "complexity.max_modules": ["xenon"],
    "deadcode.min_confidence": ["vulture"],
    "perf.tolerance": ["perf", "bench"],
}


def iter_files(root: Path, patterns: tuple[str, ...]) -> list[Path]:
    found: list[Path] = []
    for path in root.rglob("*"):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.is_file() and any(path.match(pattern) for pattern in patterns):
            found.append(path)
    return sorted(found)


def parse_workflow(path: Path) -> dict[str, Any]:
    """Extract jobs and run commands from a GitHub Actions workflow.

    Indentation-aware line scanning avoids a YAML dependency. It is accurate
    enough for evidence gathering on conventionally formatted workflows.
    """
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    jobs: list[dict[str, Any]] = []
    in_jobs = False
    current: dict[str, Any] | None = None
    block: list[str] | None = None
    block_indent = 0

    for number, raw in enumerate(lines, start=1):
        stripped = raw.strip()
        indent = len(raw) - len(raw.lstrip())

        if block is not None:
            if stripped and indent < block_indent:
                if current is not None:
                    current["steps"].append({"line": number - len(block), "run": "\n".join(block)})
                block = None
            else:
                block.append(stripped)
                continue

        if re.match(r"^jobs:\s*$", raw):
            in_jobs = True
            continue
        if not in_jobs:
            continue

        if indent == 2 and re.match(r"^[A-Za-z0-9_.-]+:\s*$", stripped):
            if current is not None:
                jobs.append(current)
            current = {"job": stripped.rstrip(":"), "line": number, "steps": [], "flags": []}
            continue

        if current is None:
            continue

        match = re.match(r"^-?\s*run:\s*(\|-?|>-?)?\s*(.*)$", stripped)
        if match:
            if match.group(1):
                block = []
                block_indent = indent + 1
            elif match.group(2):
                current["steps"].append({"line": number, "run": match.group(2)})
            continue

        uses = re.match(r"^-?\s*uses:\s*(\S+)", stripped)
        if uses:
            current["steps"].append({"line": number, "uses": uses.group(1)})
            continue

        for pattern, label in ESCAPE_HATCH_PATTERNS:
            if pattern.search(stripped):
                current["flags"].append({"line": number, "flag": label})

        guard = re.match(r"^if:\s*(.+)$", stripped)
        if guard and CONDITIONAL_ONLY.search(guard.group(1)):
            current["flags"].append({"line": number, "flag": "scheduled-or-dispatch-only"})

    if block is not None and current is not None:
        current["steps"].append({"line": len(lines), "run": "\n".join(block)})
    if current is not None:
        jobs.append(current)

    return {"file": str(path), "jobs": jobs}


def scan_declarations(root: Path) -> list[dict[str, Any]]:
    targets = iter_files(
        root,
        (
            "pyproject.toml",
            "package.json",
            "Makefile",
            "makefile",
            "vitest.config.*",
            "jest.config.*",
            "stryker.config.*",
            "Cargo.toml",
            "*.csproj",
            ".pre-commit-config.yaml",
            "*.mk",
        ),
    )
    declarations: list[dict[str, Any]] = []
    for path in targets:
        text = path.read_text(encoding="utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), start=1):
            if line.lstrip().startswith("#"):
                continue
            for pattern, kind, tool in THRESHOLD_PATTERNS:
                match = pattern.search(line)
                if not match:
                    continue
                declarations.append(
                    {
                        "kind": kind,
                        "tool": tool,
                        "value": match.group(match.lastindex or 1),
                        "file": str(path),
                        "line": number,
                        "text": line.strip()[:200],
                    }
                )
    return declarations


def scan_pyproject_pytest(root: Path) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for path in iter_files(root, ("pyproject.toml",)):
        try:
            data = toml_lib.loads(path.read_text(encoding="utf-8", errors="replace"))
        except toml_lib.TOMLDecodeError as exc:
            findings.append({"file": str(path), "error": f"unparsable: {exc}"})
            continue
        pytest_cfg = data.get("tool", {}).get("pytest", {}).get("ini_options")
        if pytest_cfg is None:
            continue
        addopts = pytest_cfg.get("addopts", "")
        addopts_text = addopts if isinstance(addopts, str) else " ".join(addopts)
        findings.append(
            {
                "file": str(path),
                "has_pytest_config": True,
                "addopts": addopts_text,
                "testpaths": pytest_cfg.get("testpaths"),
                "declares_coverage": "--cov" in addopts_text,
                "coverage_target_is_path": bool(re.search(r"--cov[= ](?![\w.]+\s|$)\S*/", addopts_text)),
                "has_coverage_section": "coverage" in data.get("tool", {}),
            }
        )
    return findings


def scan_precommit(root: Path) -> list[dict[str, Any]]:
    hooks: list[dict[str, Any]] = []
    path = root / ".pre-commit-config.yaml"
    if not path.is_file():
        return hooks
    current: dict[str, Any] | None = None
    for number, raw in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        stripped = raw.strip()
        hook_id = re.match(r"^-?\s*id:\s*(\S+)", stripped)
        if hook_id:
            if current is not None:
                hooks.append(current)
            current = {"id": hook_id.group(1), "line": number, "stages": None}
            continue
        if current is None:
            continue
        stages = re.match(r"^stages:\s*\[(.*)\]", stripped)
        if stages:
            current["stages"] = [item.strip().strip("\"'") for item in stages.group(1).split(",")]
    if current is not None:
        hooks.append(current)
    return hooks


def crossref(declarations: list[dict[str, Any]], workflows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    commands: list[dict[str, str]] = []
    for workflow in workflows:
        for job in workflow["jobs"]:
            for step in job["steps"]:
                if "run" in step:
                    commands.append(
                        {
                            "file": workflow["file"],
                            "job": job["job"],
                            "run": step["run"],
                        }
                    )

    results: list[dict[str, Any]] = []
    for declaration in declarations:
        tokens = INVOCATION_TOKENS.get(declaration["kind"], [])
        matches = [
            {"file": entry["file"], "job": entry["job"], "run": entry["run"][:200]}
            for entry in commands
            if any(token in entry["run"] for token in tokens)
        ]
        results.append(
            {
                "declaration": declaration,
                "invoked_by": matches[:5],
                "invocation_count": len(matches),
                "suspected_uninvoked": len(matches) == 0,
            }
        )
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gate_inventory.py", description=__doc__)
    parser.add_argument("root", nargs="?", default=".", type=Path)
    parser.add_argument("--json", dest="out", type=Path)
    args = parser.parse_args(argv)

    root = args.root.resolve()
    if not root.is_dir():
        print(f"not a directory: {root}", file=sys.stderr)
        return 2

    workflow_files = iter_files(root / ".github" / "workflows", ("*.yml", "*.yaml")) if (
        root / ".github" / "workflows"
    ).is_dir() else []
    workflows = [parse_workflow(path) for path in workflow_files]
    declarations = scan_declarations(root)

    payload = {
        "root": str(root),
        "workflows": workflows,
        "workflow_count": len(workflows),
        "job_count": sum(len(workflow["jobs"]) for workflow in workflows),
        "declarations": declarations,
        "pytest_configs": scan_pyproject_pytest(root),
        "precommit_hooks": scan_precommit(root),
        "crossref": crossref(declarations, workflows),
    }
    payload["suspected_uninvoked"] = [
        entry for entry in payload["crossref"] if entry["suspected_uninvoked"]
    ]

    text = json.dumps(payload, indent=2, sort_keys=True)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
        print(
            "workflows={workflow_count} jobs={job_count} declarations={n} suspected_uninvoked={u}".format(
                workflow_count=payload["workflow_count"],
                job_count=payload["job_count"],
                n=len(declarations),
                u=len(payload["suspected_uninvoked"]),
            )
        )
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
