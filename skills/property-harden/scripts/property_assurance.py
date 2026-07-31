#!/usr/bin/env python3
#
# SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
"""Deterministic assurance filter for property-based tests.

A property is only fit to propose when all five assurances hold:

  1. valid           the property collects/compiles and passes N examples
                     against unmutated source
  2. non_vacuous     the generator's rejection rate is below a threshold and at
                     least K distinct inputs actually reached the assertion
  3. sound           a large seeded run passes, repeatedly, against the current
                     implementation: the property does not flag correct code
  4. discriminating  every supplied mutant makes the property FAIL
  5. replayable      the induced failure was recorded, and re-running from the
                     recording reproduces it

Subcommands:

  stats    run the property once and print normalised generator statistics
  verify   run all five assurances for one property

Exit code is 0 when accepted, 1 when rejected, 2 when no verdict is possible.
Stdout carries the JSON verdict; human-readable progress goes to stderr.

Assurance 2 never passes by assumption. When a framework's statistics cannot be
parsed the run exits 2, because silently assuming non-vacuity is exactly the
vacuous gate this filter exists to prevent. Assurance 4 never passes by default
either: with no mutants supplied there is no evidence of discriminating power.

Only the standard library and the vendored ``_falsify`` package are used.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shlex
import sys
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _falsify import errors, probe, proc, rerun, verdict  # noqa: E402

FalsifyError = errors.FalsifyError

FRAMEWORKS = ("hypothesis", "fast-check", "proptest", "rapid", "jqwik")

DEFAULT_REGRESSION_DIR = {
    "hypothesis": ".hypothesis/examples",
    "proptest": "proptest-regressions",
    "rapid": "testdata/rapid",
    "jqwik": ".jqwik-database",
    "fast-check": None,
}

STATS_REMEDY = {
    "hypothesis": "add --hypothesis-show-statistics to the pytest invocation",
    "fast-check": "wrap the arbitrary in fc.statistics(...) or emit a FALSIFY_STATS line",
    "proptest": "statistics print only on failure; emit a FALSIFY_STATS line from the test body",
    "rapid": "rapid reports no reject counter; emit a FALSIFY_STATS line from the check body",
    "jqwik": "keep the default @Report table, or add @StatisticsReport",
}

FALSIFY_STATS_RE = re.compile(r"^[^\S\n]*FALSIFY_STATS[^\S\n]+(\{.*\})[^\S\n]*$", re.MULTILINE)


# --------------------------------------------------------------------------
# normalised statistics
# --------------------------------------------------------------------------


@dataclass
class Stats:
    """Framework-independent shape of a generator's own diagnostics."""

    framework: str
    examples_run: int
    examples_rejected: int
    distinct_observed: int
    distinct_basis: str
    events: dict[str, float] = field(default_factory=dict)
    source: str = "unknown"

    @property
    def examples_valid(self) -> int:
        return max(0, self.examples_run - self.examples_rejected)

    @property
    def rejection_rate(self) -> float:
        if self.examples_run <= 0:
            return 1.0
        return round(self.examples_rejected / self.examples_run, 4)

    def to_dict(self) -> dict[str, Any]:
        return {
            "framework": self.framework,
            "examples_run": self.examples_run,
            "examples_rejected": self.examples_rejected,
            "examples_valid": self.examples_valid,
            "rejection_rate": self.rejection_rate,
            "distinct_observed": self.distinct_observed,
            "distinct_basis": self.distinct_basis,
            "events": self.events,
            "source": self.source,
        }


def _finish(framework: str, run: int, rejected: int, events: dict[str, float], source: str) -> Stats | None:
    if run <= 0:
        return None
    valid = max(0, run - rejected)
    basis = "event_labels" if events else "valid_examples"
    distinct = len(events) if events else valid
    return Stats(framework, run, rejected, distinct, basis, events, source)


def parse_falsify_stats(text: str, framework: str) -> Stats | None:
    """Parse the framework-agnostic escape hatch: a FALSIFY_STATS JSON line."""
    run = 0
    rejected = 0
    declared_distinct = 0
    events: dict[str, float] = {}
    seen = False
    for blob in FALSIFY_STATS_RE.findall(text):
        try:
            record = json.loads(blob)
        except json.JSONDecodeError:
            continue
        seen = True
        run += int(record.get("examples_run", 0))
        rejected += int(record.get("examples_rejected", 0))
        declared_distinct = max(declared_distinct, int(record.get("distinct_observed", 0)))
        for key, value in (record.get("events") or {}).items():
            events[str(key)] = float(value)
    if not seen or run <= 0:
        return None
    stats = _finish(framework, run, rejected, events, "falsify-stats-line")
    if stats and declared_distinct:
        stats.distinct_observed = declared_distinct
        stats.distinct_basis = "declared"
    return stats


HYPOTHESIS_COUNTS_RE = re.compile(
    r"(\d+)\s+passing(?:\s+examples?)?,\s*(\d+)\s+failing(?:\s+examples?)?,\s*(?:and\s+)?(\d+)\s+invalid"
)
HYPOTHESIS_EVENT_RE = re.compile(r"^\s*\*\s+(\d+(?:\.\d+)?)%[,:]\s*(.+?)\s*$", re.MULTILINE)


def parse_hypothesis(text: str) -> Stats | None:
    counts = HYPOTHESIS_COUNTS_RE.findall(text)
    if not counts:
        return None
    passing = sum(int(a) for a, _, _ in counts)
    failing = sum(int(b) for _, b, _ in counts)
    invalid = sum(int(c) for _, _, c in counts)
    events = {label: float(pct) for pct, label in HYPOTHESIS_EVENT_RE.findall(text)}
    return _finish("hypothesis", passing + failing + invalid, invalid, events, "hypothesis-statistics-block")


FASTCHECK_PRECOND_RE = re.compile(r"Ran (\d+) time\(s\), got (\d+) pre-condition failures")
FASTCHECK_STAT_RE = re.compile(r"^(.*?)\.{2,}\s*(\d+(?:\.\d+)?)%\s*$", re.MULTILINE)


def parse_fastcheck(text: str) -> Stats | None:
    aborted = FASTCHECK_PRECOND_RE.search(text)
    events = {label.strip(): float(pct) for label, pct in FASTCHECK_STAT_RE.findall(text)}
    if aborted:
        ran = int(aborted.group(1))
        rejected = int(aborted.group(2))
        return _finish("fast-check", ran + rejected, rejected, events, "fast-check-precondition-abort")
    return None


PROPTEST_SUCCESSES_RE = re.compile(r"^\s*successes:\s*(\d+)\s*$", re.MULTILINE)
PROPTEST_LOCAL_RE = re.compile(r"^\s*local rejects:\s*(\d+)\s*$", re.MULTILINE)
PROPTEST_GLOBAL_RE = re.compile(r"^\s*global rejects:\s*(\d+)\s*$", re.MULTILINE)


def parse_proptest(text: str) -> Stats | None:
    successes = PROPTEST_SUCCESSES_RE.findall(text)
    if not successes:
        return None
    passed = sum(int(value) for value in successes)
    rejected = sum(int(value) for value in PROPTEST_LOCAL_RE.findall(text))
    rejected += sum(int(value) for value in PROPTEST_GLOBAL_RE.findall(text))
    return _finish("proptest", passed + rejected, rejected, {}, "proptest-failure-report")


RAPID_INVALID_RE = re.compile(r"(\d+)\s+invalid", re.IGNORECASE)


def parse_rapid(text: str) -> Stats | None:
    # rapid prints a pass count but no reject counter, so a parse without an
    # explicit invalid-input count cannot support a non-vacuity claim.
    if not RAPID_INVALID_RE.search(text):
        return None
    ran = re.search(r"\[rapid\]\s+(?:OK, passed|failed after)\s+(\d+)\s+tests", text)
    if not ran:
        return None
    invalid = int(RAPID_INVALID_RE.search(text).group(1))
    return _finish("rapid", int(ran.group(1)) + invalid, invalid, {}, "rapid-log")


JQWIK_TRIES_RE = re.compile(r"^\s*tries\s*=\s*(\d+)", re.MULTILINE)
JQWIK_CHECKS_RE = re.compile(r"^\s*checks\s*=\s*(\d+)", re.MULTILINE)
JQWIK_STAT_RE = re.compile(r"^\s*(.+?)\s*\((\d+)\)\s*:\s*(\d+(?:\.\d+)?)\s*%", re.MULTILINE)


def parse_jqwik(text: str) -> Stats | None:
    tries = JQWIK_TRIES_RE.search(text)
    checks = JQWIK_CHECKS_RE.search(text)
    if not tries or not checks:
        return None
    total = int(tries.group(1))
    reached = int(checks.group(1))
    events = {label: float(pct) for label, _, pct in JQWIK_STAT_RE.findall(text)}
    return _finish("jqwik", total, max(0, total - reached), events, "jqwik-report-table")


PARSERS: dict[str, Callable[[str], Stats | None]] = {
    "hypothesis": parse_hypothesis,
    "fast-check": parse_fastcheck,
    "proptest": parse_proptest,
    "rapid": parse_rapid,
    "jqwik": parse_jqwik,
}


def parse_stats(framework: str, text: str) -> Stats:
    stats = PARSERS[framework](text) or parse_falsify_stats(text, framework)
    if stats is None:
        raise FalsifyError(
            f"statistics unavailable for framework {framework}, cannot prove non-vacuity: "
            f"{STATS_REMEDY[framework]}"
        )
    return stats


# --------------------------------------------------------------------------
# replay tokens
# --------------------------------------------------------------------------


@dataclass
class Replay:
    kind: str
    token: str
    arg: str | None = None
    env: dict[str, str] = field(default_factory=dict)


def replay_hypothesis(text: str) -> Replay | None:
    blob = re.search(r"@reproduce_failure\([^)]*\)", text)
    if blob:
        return Replay("reproduce_failure", blob.group(0))
    if "Falsifying example" in text:
        return Replay("example-database", "falsifying example written to the Hypothesis database")
    return None


def replay_fastcheck(text: str) -> Replay | None:
    found = re.search(r"seed:\s*(-?\d+)\s*,\s*path:\s*[\"']([^\"']*)[\"']", text)
    if not found:
        return None
    seed, path = found.group(1), found.group(2)
    return Replay(
        "seed+path",
        f"seed={seed} path={path}",
        env={"FALSIFY_REPLAY_SEED": seed, "FALSIFY_REPLAY_PATH": path},
    )


def replay_proptest(text: str) -> Replay | None:
    saved = re.search(r"Saving this and future failures in (\S+)", text)
    if saved:
        return Replay("regression-file", saved.group(1))
    seed = re.search(r"^\s*cc\s+([0-9a-f]{8,})\s*$", text, re.MULTILINE)
    if seed:
        return Replay("cc-line", seed.group(1))
    return None


def replay_rapid(text: str) -> Replay | None:
    failfile = re.search(r'-rapid\.failfile=["\']?([^"\'\s]+)', text)
    if failfile:
        return Replay("failfile", failfile.group(1), arg=f"-rapid.failfile={failfile.group(1)}")
    seed = re.search(r"-rapid\.seed=(\d+)", text)
    if seed:
        return Replay("seed", seed.group(1), arg=f"-rapid.seed={seed.group(1)}")
    return None


def replay_jqwik(text: str) -> Replay | None:
    seed = re.search(r"^\s*seed\s*=\s*(-?\d+)", text, re.MULTILINE)
    if seed:
        return Replay("seed", seed.group(1), env={"FALSIFY_REPLAY_SEED": seed.group(1)})
    return None


REPLAYS: dict[str, Callable[[str], Replay | None]] = {
    "hypothesis": replay_hypothesis,
    "fast-check": replay_fastcheck,
    "proptest": replay_proptest,
    "rapid": replay_rapid,
    "jqwik": replay_jqwik,
}


# --------------------------------------------------------------------------
# mutants
# --------------------------------------------------------------------------


@dataclass
class Mutant:
    name: str
    find: str
    replace: str
    count: int = 1


def _mutant_from_pair(spec: str) -> Mutant:
    find, _, replace = spec.partition("=>")
    if not find:
        raise FalsifyError(f"malformed mutant, expected 'find=>replace': {spec!r}")
    return Mutant(name=spec[:120], find=find, replace=replace)


def _mutant_from_record(record: Any) -> Mutant:
    if isinstance(record, str):
        return _mutant_from_pair(record)
    if not isinstance(record, dict) or "find" not in record:
        raise FalsifyError(f"malformed mutant record, expected a 'find' key: {record!r}")
    find = str(record["find"])
    replace = str(record.get("replace", ""))
    return Mutant(
        name=str(record.get("name") or f"{find}=>{replace}")[:120],
        find=find,
        replace=replace,
        count=int(record.get("count", 1)),
    )


def load_mutants(specs: list[str]) -> list[Mutant]:
    mutants: list[Mutant] = []
    for spec in specs or []:
        if "=>" in spec:
            mutants.append(_mutant_from_pair(spec))
            continue
        path = Path(spec)
        if not path.is_file():
            raise FalsifyError(f"mutant spec is neither 'find=>replace' nor a readable file: {spec!r}")
        payload = json.loads(path.read_text(encoding="utf-8"))
        records = payload.get("mutants", payload) if isinstance(payload, dict) else payload
        if not isinstance(records, list):
            raise FalsifyError(f"mutant file must hold a list of mutants: {spec!r}")
        mutants.extend(_mutant_from_record(record) for record in records)
    return mutants


# --------------------------------------------------------------------------
# process plumbing
# --------------------------------------------------------------------------


@contextlib.contextmanager
def env_overrides(values: dict[str, str]) -> Iterator[None]:
    saved = {key: os.environ.get(key) for key in values}
    os.environ.update({key: str(value) for key, value in values.items()})
    try:
        yield
    finally:
        for key, previous in saved.items():
            if previous is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = previous


def runtime_env(framework: str, examples: int, seed: int) -> dict[str, str]:
    values = {"PROPERTY_EXAMPLES": str(examples), "PROPERTY_SEED": str(seed)}
    if framework == "proptest":
        values["PROPTEST_CASES"] = str(examples)
    return values


def format_command(template: str, *, examples: int, seed: int) -> str:
    return template.replace("{examples}", str(examples)).replace("{seed}", str(seed))


_TEE = (
    "import subprocess,sys,pathlib;"
    "cap=pathlib.Path(sys.argv[1]);"
    "r=subprocess.run(sys.argv[2:],capture_output=True,text=True);"
    "out=(r.stdout or '')+(r.stderr or '');"
    "cap.write_text(out,encoding='utf-8');"
    "sys.stderr.write(out);"
    "sys.exit(r.returncode)"
)


def tee_command(command: str, capture: Path, *, use_shell: bool) -> str:
    """Wrap a command so its combined output lands in a file, exit code intact."""
    inner = ["/bin/sh", "-c", command] if use_shell else shlex.split(command)
    return shlex.join([sys.executable, "-c", _TEE, str(capture), *inner])


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(root: Path | None) -> dict[str, str]:
    if root is None or not root.exists():
        return {}
    if root.is_file():
        return {root.name: digest(root)}
    return {
        str(entry.relative_to(root)): digest(entry)
        for entry in sorted(root.rglob("*"))
        if entry.is_file()
    }


def snapshot_delta(before: dict[str, str], after: dict[str, str]) -> list[str]:
    return sorted(name for name, value in after.items() if before.get(name) != value)


# --------------------------------------------------------------------------
# subcommands
# --------------------------------------------------------------------------


def run_property(args: argparse.Namespace, *, examples: int, seed: int) -> tuple[int, str]:
    command = format_command(args.property_cmd, examples=examples, seed=seed)
    with env_overrides(runtime_env(args.framework, examples, seed)):
        return proc.run(command, use_shell=args.shell, cwd=args.cwd, timeout=args.timeout)


def cmd_stats(args: argparse.Namespace) -> int:
    code, text = run_property(args, examples=args.examples, seed=args.seed)
    stats = parse_stats(args.framework, text)
    print(json.dumps({"exit_code": code, "statistics": stats.to_dict()}, indent=2, sort_keys=True))
    return 0


def check_discriminating(
    args: argparse.Namespace, target: Path, mutants: list[Mutant], source: str
) -> tuple[dict, list[dict]]:
    command = format_command(args.property_cmd, examples=args.examples, seed=args.seed)
    results: list[dict[str, Any]] = []
    with env_overrides(runtime_env(args.framework, args.examples, args.seed)):
        for mutant in mutants:
            if mutant.find not in source:
                results.append(
                    {
                        "mutant": mutant.name,
                        "discriminated": False,
                        "detail": "find string absent from --target-file; the mutant was never injected",
                    }
                )
                continue
            outcome = probe.probe_patch(
                target_file=str(target),
                find=mutant.find,
                replace=mutant.replace,
                artifact_cmd=command,
                expect="fail",
                use_shell=args.shell,
                cwd=args.cwd,
                timeout=args.timeout,
                count=mutant.count,
            )
            results.append(
                {
                    "mutant": mutant.name,
                    "discriminated": bool(outcome.ok),
                    "detail": outcome.detail,
                    "property_exit": outcome.artifact_exit,
                }
            )
    missed = [entry["mutant"] for entry in results if not entry["discriminated"]]
    if not mutants:
        summary = "no mutants supplied; --mutants is required to prove discriminating power"
    elif missed:
        summary = f"{len(results) - len(missed)}/{len(results)} discriminated, missed: {missed}"
    else:
        summary = f"{len(results)}/{len(results)} mutants made the property fail"
    return verdict.check("discriminating", bool(mutants) and not missed, summary), results


def check_replayable(
    args: argparse.Namespace, target: Path, mutant: Mutant | None
) -> tuple[dict, dict[str, Any]]:
    evidence: dict[str, Any] = {"mutant": mutant.name if mutant else None}
    if mutant is None:
        return verdict.check("replayable", False, "no discriminated mutant available to induce a failure"), evidence

    root = Path(args.cwd or ".")
    regression = args.regression_dir or DEFAULT_REGRESSION_DIR[args.framework]
    regression_path = (root / regression) if regression else None
    before = snapshot(regression_path)

    command = format_command(args.property_cmd, examples=args.examples, seed=args.seed)
    with tempfile.TemporaryDirectory(prefix="property-replay-") as workdir:
        capture = Path(workdir) / "failure.log"
        capture.write_text("", encoding="utf-8")
        with env_overrides(runtime_env(args.framework, args.examples, args.seed)):
            induced = probe.probe_patch(
                target_file=str(target),
                find=mutant.find,
                replace=mutant.replace,
                artifact_cmd=tee_command(command, capture, use_shell=args.shell),
                expect="fail",
                use_shell=False,
                cwd=args.cwd,
                timeout=args.timeout,
                count=mutant.count,
            )
        failure_text = capture.read_text(encoding="utf-8", errors="replace")

    token = REPLAYS[args.framework](failure_text)
    delta = snapshot_delta(before, snapshot(regression_path))
    evidence.update(
        {
            "regression_dir": str(regression_path) if regression_path else None,
            "regression_entries_written": delta,
            "replay_token": token.token if token else None,
            "replay_kind": token.kind if token else None,
            "shrink_terminated": induced.artifact_exit != 124,
        }
    )

    if not induced.ok:
        return verdict.check("replayable", False, f"could not induce a failure to replay: {induced.detail}"), evidence
    if not delta and token is None:
        return (
            verdict.check(
                "replayable",
                False,
                f"the failure left no regression entry under {regression_path} and no parseable replay token",
            ),
            evidence,
        )
    if induced.artifact_exit == 124:
        return verdict.check("replayable", False, "the failing run hit the timeout; shrinking did not terminate"), evidence

    replay_cmd = command + (f" {token.arg}" if token and token.arg else "")
    replay_env = dict(runtime_env(args.framework, args.examples, args.seed))
    replay_env.update(token.env if token else {})
    with env_overrides(replay_env):
        replayed = probe.probe_patch(
            target_file=str(target),
            find=mutant.find,
            replace=mutant.replace,
            artifact_cmd=replay_cmd,
            expect="fail",
            use_shell=args.shell,
            cwd=args.cwd,
            timeout=args.timeout,
            count=mutant.count,
        )
    evidence["replay_command"] = replay_cmd
    evidence["replay_exit"] = replayed.artifact_exit
    detail = "recorded {} entr(y|ies), token {}, replay reproduced the failure".format(
        len(delta), token.kind if token else "none"
    )
    return verdict.check("replayable", bool(replayed.ok), detail if replayed.ok else replayed.detail), evidence


def cmd_verify(args: argparse.Namespace) -> int:
    target = Path(args.cwd or ".") / args.target_file if not Path(args.target_file).is_absolute() else Path(args.target_file)
    if not target.is_file():
        raise FalsifyError(f"--target-file does not exist: {target}")
    source = target.read_text(encoding="utf-8")
    source_digest_before = digest(target)
    mutants = load_mutants(args.mutants)

    checks: list[dict[str, Any]] = []

    code, text = run_property(args, examples=args.examples, seed=args.seed)
    checks.append(verdict.check("valid", code == 0, f"property exit {code} over {args.examples} examples"))

    stats = parse_stats(args.framework, text)
    non_vacuous = stats.rejection_rate <= args.max_rejection_rate and stats.distinct_observed >= args.min_distinct
    checks.append(
        verdict.check(
            "non_vacuous",
            non_vacuous,
            "rejection {:.2%} (max {:.2%}), {} distinct by {} (min {})".format(
                stats.rejection_rate,
                args.max_rejection_rate,
                stats.distinct_observed,
                stats.distinct_basis,
                args.min_distinct,
            ),
        )
    )

    sound_cmd = format_command(args.property_cmd, examples=args.sound_examples, seed=args.seed)
    with env_overrides(runtime_env(args.framework, args.sound_examples, args.seed)):
        sound = rerun.rerun(
            sound_cmd,
            repeats=args.repeats,
            reseed_arg=args.seed_arg,
            use_shell=args.shell,
            cwd=args.cwd,
            timeout=args.timeout,
            expect="pass",
        )
    checks.append(verdict.check("sound", bool(sound.ok), f"{args.sound_examples} examples; {sound.detail}"))

    discriminating, mutant_results = check_discriminating(args, target, mutants, source)
    checks.append(discriminating)

    first_killer = next(
        (mutant for mutant, entry in zip(mutants, mutant_results) if entry["discriminated"]),
        None,
    )
    replayable, replay_evidence = check_replayable(args, target, first_killer)
    checks.append(replayable)

    source_digest_after = digest(target)
    if source_digest_after != source_digest_before:
        raise FalsifyError(
            f"{target} was not restored after mutant injection; refusing to report a verdict on a dirty tree"
        )

    payload = {
        "framework": args.framework,
        "property_cmd": args.property_cmd,
        "target_file": str(target),
        "target_sha256": source_digest_after,
        "statistics": stats.to_dict(),
        "mutants": mutant_results,
        "mutants_missed": [entry["mutant"] for entry in mutant_results if not entry["discriminated"]],
        "replay": replay_evidence,
    }
    return verdict.emit(payload, checks)


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="property_assurance.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--framework", required=True, choices=list(FRAMEWORKS))
    parser.add_argument(
        "--property-cmd",
        required=True,
        help="Command running only the property under test. "
        "The tokens {examples} and {seed} are substituted; PROPERTY_EXAMPLES and "
        "PROPERTY_SEED are exported for frameworks with no command-line equivalent.",
    )
    parser.add_argument("--examples", type=int, default=200, help="Example budget for the valid check.")
    parser.add_argument("--seed", type=int, default=0, help="Seed pinned into {seed} and PROPERTY_SEED.")
    parser.add_argument("--shell", action="store_true", help="Run commands through a shell.")
    parser.add_argument("--cwd", help="Working directory for every command.")
    parser.add_argument("--timeout", type=int, default=900)

    sub = parser.add_subparsers(dest="command", required=True)

    stats = sub.add_parser("stats", help="Print normalised generator statistics for one run.")
    stats.set_defaults(func=cmd_stats)

    verify = sub.add_parser("verify", help="Run all five assurances for one property.")
    verify.add_argument("--target-file", required=True, help="Source file the mutants are injected into.")
    verify.add_argument(
        "--mutants",
        action="append",
        default=[],
        metavar="FIND=>REPLACE|FILE",
        help="Repeatable. Either a literal 'find=>replace' pair or a path to a JSON "
        "file holding a list of such pairs or of {name, find, replace, count} objects.",
    )
    verify.add_argument("--sound-examples", type=int, default=2000)
    verify.add_argument("--max-rejection-rate", type=float, default=0.20)
    verify.add_argument("--min-distinct", type=int, default=50)
    verify.add_argument("--repeats", type=int, default=3)
    verify.add_argument("--seed-arg", help="Argument forcing a different seed, appended once during the sound check.")
    verify.add_argument("--regression-dir", help="Overrides the framework's default regression corpus location.")
    verify.set_defaults(func=cmd_verify)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if os.environ.get("ASSURANCE_DEBUG"):
        print(json.dumps(vars(args), default=str, indent=2), file=sys.stderr)
    try:
        return int(args.func(args))
    except FalsifyError as exc:
        print(f"property assurance error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
