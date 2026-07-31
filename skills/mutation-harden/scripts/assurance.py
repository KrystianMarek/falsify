#!/usr/bin/env python3
#
# SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
"""Deterministic assurance filter for mutation kill-tests.

A generated test is only fit to propose when all five assurances hold:

  1. buildable       the test collects/compiles
  2. passing         the test passes against unmutated source
  3. non_flaky       the test passes N consecutive runs, plus a reseeded run
  4. hardening       the target mutant transitions survived -> killed
  5. non_regressive  no previously killed mutant regresses, and the repository's
                     own coverage gate still passes

Subcommands:

  baseline   run the mutation gate and record a normalised status map
  verify     run all five checks for one mutant against a recorded baseline
  statuses   print the normalised status map only

Exit code is 0 only when every requested check passes. Stdout carries a JSON
verdict; human-readable progress goes to stderr.

Only the standard library is used, so this runs in any repository toolchain.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _falsify import engines, rerun as rerun_mod, verdict  # noqa: E402
from _falsify.engines import KILLED, NOT_CHECKED, summarise  # noqa: E402
from _falsify.errors import EXIT_ERROR, FalsifyError  # noqa: E402
from _falsify.proc import run  # noqa: E402

def cmd_statuses(args: argparse.Namespace) -> int:
    statuses = engines.read_statuses(args.engine, status_file=args.status_file, status_cmd=args.status_cmd, use_shell=args.shell)
    print(json.dumps({"statuses": statuses, "summary": summarise(statuses)}, indent=2, sort_keys=True))
    return 0


def cmd_baseline(args: argparse.Namespace) -> int:
    if args.mutation_cmd:
        run(args.mutation_cmd, use_shell=args.shell, timeout=args.mutation_timeout)
    statuses = engines.read_statuses(args.engine, status_file=args.status_file, status_cmd=args.status_cmd, use_shell=args.shell)
    summary = summarise(statuses)
    if summary["total"] == 0:
        print(
            "refusing to record an empty baseline: the scoped run produced zero mutants",
            file=sys.stderr,
        )
        return EXIT_ERROR
    payload = {
        "scope": args.scope,
        "engine": args.engine,
        "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "statuses": statuses,
        "summary": summary,
    }
    Path(args.out).write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


_check = verdict.check


def cmd_verify(args: argparse.Namespace) -> int:
    baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
    before: dict[str, str] = baseline["statuses"]
    if args.mutant not in before:
        raise FalsifyError(
            f"mutant {args.mutant!r} is absent from the baseline; "
            "re-record the baseline for the current scope"
        )
    if before[args.mutant] == KILLED:
        raise FalsifyError(f"mutant {args.mutant!r} was already killed in the baseline")

    checks: list[dict[str, Any]] = []

    if args.collect_cmd:
        code, _ = run(args.collect_cmd, use_shell=args.shell, timeout=args.test_timeout)
        checks.append(_check("buildable", code == 0, f"collect exit {code}"))
    else:
        checks.append(_check("buildable", True, "no --collect-cmd supplied; folded into passing"))

    code, _ = run(args.test_cmd, use_shell=args.shell, timeout=args.test_timeout)
    checks.append(_check("passing", code == 0, f"test exit {code}"))

    if code == 0:
        repeated = rerun_mod.rerun(
            args.test_cmd,
            repeats=max(0, args.repeats - 1),
            reseed_arg=args.reseed_arg,
            use_shell=args.shell,
            timeout=args.test_timeout,
        )
        flaky_ok, flaky_detail = repeated.ok, repeated.detail
    else:
        flaky_ok, flaky_detail = False, "skipped: the test did not pass its first run"
    checks.append(_check("non_flaky", flaky_ok, flaky_detail))

    if args.mutation_cmd:
        run(args.mutation_cmd, use_shell=args.shell, timeout=args.mutation_timeout)
    after = engines.read_statuses(args.engine, status_file=args.status_file, status_cmd=args.status_cmd, use_shell=args.shell)
    summary_after = summarise(after)

    target_after = after.get(args.mutant)
    checks.append(
        _check(
            "hardening",
            target_after == KILLED,
            f"{before[args.mutant]} -> {target_after or 'absent'}",
        )
    )

    regressions = sorted(
        mutant
        for mutant, status in before.items()
        if status == KILLED and after.get(mutant, NOT_CHECKED) != KILLED
    )
    total_drift = summary_after["total"] != baseline["summary"]["total"]
    score_ok = summary_after["score"] >= baseline["summary"]["score"]

    coverage_ok = True
    coverage_detail = "no --coverage-cmd supplied"
    if args.coverage_cmd:
        rc, _ = run(args.coverage_cmd, use_shell=args.shell, timeout=args.test_timeout)
        coverage_ok = rc == 0
        coverage_detail = f"coverage gate exit {rc}"

    checks.append(
        _check(
            "non_regressive",
            not regressions and score_ok and not total_drift and coverage_ok,
            "regressions={} score {}->{} total_drift={} {}".format(
                len(regressions),
                baseline["summary"]["score"],
                summary_after["score"],
                total_drift,
                coverage_detail,
            ),
        )
    )

    return verdict.emit(
        {
            "mutant": args.mutant,
            "engine": args.engine,
            "regressed_mutants": regressions,
            "summary_before": baseline["summary"],
            "summary_after": summary_after,
        },
        checks,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="assurance.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--engine",
        required=True,
        choices=engines.ENGINES,
    )
    parser.add_argument("--status-cmd", help="Command whose stdout carries the mutation results.")
    parser.add_argument("--status-file", help="File carrying the mutation results.")
    parser.add_argument("--mutation-cmd", help="Scoped mutation run to execute before reading results.")
    parser.add_argument("--shell", action="store_true", help="Run commands through a shell.")
    parser.add_argument("--mutation-timeout", type=int, default=3600)
    parser.add_argument("--test-timeout", type=int, default=900)

    sub = parser.add_subparsers(dest="command", required=True)

    baseline = sub.add_parser("baseline", help="Record the pre-change status map.")
    baseline.add_argument("--scope", required=True)
    baseline.add_argument("--out", required=True)
    baseline.set_defaults(func=cmd_baseline)

    statuses = sub.add_parser("statuses", help="Print the normalised status map.")
    statuses.set_defaults(func=cmd_statuses)

    verify = sub.add_parser("verify", help="Run the five assurance checks for one mutant.")
    verify.add_argument("--mutant", required=True)
    verify.add_argument("--baseline", required=True)
    verify.add_argument("--test-cmd", required=True, help="Command running only the new or changed tests.")
    verify.add_argument("--collect-cmd", help="Collection-only command, for example pytest --collect-only.")
    verify.add_argument("--coverage-cmd", help="The repository's own coverage gate command.")
    verify.add_argument("--repeats", type=int, default=3)
    verify.add_argument("--reseed-arg", help="Extra argument forcing a different random order, run once.")
    verify.set_defaults(func=cmd_verify)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if os.environ.get("ASSURANCE_DEBUG"):
        print(json.dumps(vars(args), default=str, indent=2), file=sys.stderr)
    try:
        return int(args.func(args))
    except FalsifyError as exc:
        print(f"assurance error: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
