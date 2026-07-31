#
# SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
"""Mutation-engine result parsing, normalised to one status vocabulary.

Six engines report the same six outcomes under different names. Every falsify
skill that reasons about mutants reads them through this module, so a skill
never learns an engine's spelling.

The normalised vocabulary deliberately keeps ``no_tests``, ``timeout`` and
``not_checked`` distinct from ``survived``. Collapsing them is the most common
analysis error: a ``no_tests`` mutant almost never means "no test exists", it
means the covering suite is not bound to the mutant, and writing a new test
will not change the status.
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from typing import Any

from .errors import FalsifyError
from .proc import run

KILLED = "killed"
SURVIVED = "survived"
NO_TESTS = "no_tests"
TIMEOUT = "timeout"
SKIPPED = "skipped"
NOT_CHECKED = "not_checked"

ENGINES = ["mutmut", "gremlins", "stryker", "cargo-mutants", "pit", "custom"]

#: Statuses excluded from the score denominator: the engine could not evaluate them.
NON_EVALUABLE = {SKIPPED}

#: Statuses that mean the mutant is not caught. Distinct causes, distinct fixes.
BAD_STATES = {SURVIVED, NO_TESTS, TIMEOUT, NOT_CHECKED}

MUTMUT_STATUS_ALIASES = {
    "killed": KILLED,
    "survived": SURVIVED,
    "no tests": NO_TESTS,
    "no_tests": NO_TESTS,
    "timeout": TIMEOUT,
    "suspicious": TIMEOUT,
    "skipped": SKIPPED,
    "not checked": NOT_CHECKED,
    "not_checked": NOT_CHECKED,
}

GREMLINS_STATUS_ALIASES = {
    "KILLED": KILLED,
    "LIVED": SURVIVED,
    "NOT COVERED": NO_TESTS,
    "NOT_COVERED": NO_TESTS,
    "TIMED OUT": TIMEOUT,
    "TIMED_OUT": TIMEOUT,
    "NOT VIABLE": SKIPPED,
    "NOT_VIABLE": SKIPPED,
    "SKIPPED": SKIPPED,
}

STRYKER_STATUS_ALIASES = {
    "Killed": KILLED,
    "Survived": SURVIVED,
    "NoCoverage": NO_TESTS,
    "Timeout": TIMEOUT,
    "CompileError": SKIPPED,
    "Ignored": SKIPPED,
    "RuntimeError": NOT_CHECKED,
}

CARGO_MUTANTS_STATUS_ALIASES = {
    "CaughtMutant": KILLED,
    "MissedMutant": SURVIVED,
    "Timeout": TIMEOUT,
    "Unviable": SKIPPED,
    "Failure": NOT_CHECKED,
    "Success": SURVIVED,
}


def parse_mutmut(text: str) -> dict[str, str]:
    statuses: dict[str, str] = {}
    current: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        header = line.split("(")[0].strip().lower().rstrip(":")
        if header in MUTMUT_STATUS_ALIASES and (line.endswith(")") or line.endswith(":")):
            current = MUTMUT_STATUS_ALIASES[header]
            continue
        if current is None:
            continue
        token = line.strip("- ").strip()
        if token and " " not in token and "." in token:
            statuses[token] = current
    return statuses


def parse_gremlins(payload: dict[str, Any]) -> dict[str, str]:
    statuses: dict[str, str] = {}
    for entry in payload.get("files", []):
        path = entry.get("file_name", "?")
        for mutation in entry.get("mutations", []):
            key = "{}:{}:{}:{}".format(
                path,
                mutation.get("line", "?"),
                mutation.get("column", "?"),
                mutation.get("type", "?"),
            )
            statuses[key] = GREMLINS_STATUS_ALIASES.get(str(mutation.get("status")), NOT_CHECKED)
    return statuses


def parse_stryker(payload: dict[str, Any]) -> dict[str, str]:
    statuses: dict[str, str] = {}
    for path, entry in (payload.get("files") or {}).items():
        for mutant in entry.get("mutants", []):
            location = (mutant.get("location") or {}).get("start") or {}
            key = mutant.get("id") or "{}:{}:{}:{}".format(
                path,
                location.get("line", "?"),
                location.get("column", "?"),
                mutant.get("mutatorName", "?"),
            )
            statuses[str(key)] = STRYKER_STATUS_ALIASES.get(str(mutant.get("status")), NOT_CHECKED)
    return statuses


def parse_cargo_mutants(payload: dict[str, Any]) -> dict[str, str]:
    statuses: dict[str, str] = {}
    for outcome in payload.get("outcomes", []):
        mutant = (outcome.get("scenario") or {}).get("Mutant") or {}
        if not mutant:
            continue
        key = "{}:{}:{}".format(
            mutant.get("file", "?"),
            mutant.get("line", "?"),
            mutant.get("replacement", mutant.get("function", "?")),
        )
        statuses[key] = CARGO_MUTANTS_STATUS_ALIASES.get(str(outcome.get("summary")), NOT_CHECKED)
    return statuses


def parse_pit(text: str) -> dict[str, str]:
    statuses: dict[str, str] = {}
    root = ET.fromstring(text)  # noqa: S314
    for mutation in root.iter("mutation"):
        key = "{}:{}:{}".format(
            mutation.findtext("mutatedClass", "?"),
            mutation.findtext("lineNumber", "?"),
            mutation.findtext("mutator", "?"),
        )
        detected = (mutation.get("detected") or "").lower() == "true"
        status = str(mutation.get("status") or "")
        if status == "TIMED_OUT":
            statuses[key] = TIMEOUT
        elif status == "NO_COVERAGE":
            statuses[key] = NO_TESTS
        else:
            statuses[key] = KILLED if detected else SURVIVED
    return statuses


def parse_jsonl(text: str) -> dict[str, str]:
    statuses: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        record = json.loads(line)
        statuses[str(record["mutant"])] = str(record["status"]).lower()
    return statuses


def parse(engine: str, text: str) -> dict[str, str]:
    """Normalise one engine's raw results into ``{mutant_id: status}``."""
    if engine == "mutmut":
        return parse_mutmut(text)
    if engine == "pit":
        return parse_pit(text)
    if engine == "custom":
        return parse_jsonl(text)

    payload = json.loads(text)
    if engine == "gremlins":
        return parse_gremlins(payload)
    if engine == "stryker":
        return parse_stryker(payload)
    if engine == "cargo-mutants":
        return parse_cargo_mutants(payload)
    raise FalsifyError(f"unsupported engine: {engine}")


def read_statuses(
    engine: str,
    *,
    status_file: str | None = None,
    status_cmd: str | None = None,
    use_shell: bool = False,
) -> dict[str, str]:
    """Read results from a file or a command and normalise them."""
    if status_file:
        from pathlib import Path

        text = Path(status_file).read_text(encoding="utf-8")
    elif status_cmd:
        code, text = run(status_cmd, use_shell=use_shell)
        if code != 0 and not text.strip():
            raise FalsifyError(f"status command failed with no output: {status_cmd}")
    else:
        raise FalsifyError("one of status_file or status_cmd is required")
    return parse(engine, text)


def summarise(statuses: dict[str, str]) -> dict[str, Any]:
    """Count statuses and compute the mutation score over evaluable mutants."""
    counts: dict[str, Any] = {
        "total": len(statuses),
        KILLED: 0,
        SURVIVED: 0,
        NO_TESTS: 0,
        TIMEOUT: 0,
        SKIPPED: 0,
        NOT_CHECKED: 0,
    }
    for status in statuses.values():
        if status in counts:
            counts[status] += 1
    evaluable = counts["total"] - sum(counts[state] for state in NON_EVALUABLE)
    counts["score"] = round(100.0 * counts[KILLED] / evaluable, 2) if evaluable else 0.0
    return counts
