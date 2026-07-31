#!/usr/bin/env python3
#
# SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
"""Deterministic filter for flaky-test triage.

A test is only labelled flaky once both outcomes have been observed at a fixed
commit under a fixed, recorded environment. A deflaking fix is only accepted
once it has been proved that the test can still fail.

Subcommands:

  observe      run a test N times under a pinned environment and decide whether
               the flaky claim is proven; writes an observation record
  classify     run the discrimination matrix, name a single class, and verify
               that the replay recipe actually replays
  quarantine   emit a non-silencing quarantine patch proposal, and with
               --verify re-read the CI configuration to confirm the test still
               executes in a non-gating lane
  verify-fix   assurances 4 and 5 for a proposed deflaking fix

Exit codes: 0 accepted, 1 rejected or findings, 2 environment error.
JSON goes to stdout; human-readable progress goes to stderr.

Standard library only, beyond the vendored _falsify package.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fnmatch
import hashlib
import json
import os
import pathlib
import re
import sys
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from _falsify import probe, proc, rerun, verdict  # noqa: E402
from _falsify.errors import FalsifyError  # noqa: E402

PINNED_KEYS = ("TZ", "LANG", "LC_ALL", "PYTHONHASHSEED", "seed", "workers")

NOISE = [
    (re.compile(r"0x[0-9a-fA-F]{4,}"), "0xADDR"),
    (re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}[.,0-9+Z:-]*"), "<TS>"),
    (re.compile(r"\b\d+(\.\d+)?\s?(ms|s|seconds|sec)\b"), "<DUR>"),
    (re.compile(r"(/private)?/(tmp|var/folders)/[^\s'\"]+"), "<TMP>"),
    (re.compile(r"\bpid[= ]\d+", re.IGNORECASE), "pid=<PID>"),
    (re.compile(r"\bport[= ]\d+", re.IGNORECASE), "port=<PORT>"),
    (re.compile(r"gw\d+"), "gw<N>"),
]

# Env-only configurations work for every runner; the rest need runner flags.
ALT_TZ = "Pacific/Kiritimati"
ALT_LANG = "tr_TR.UTF-8"

RUNNER_FLAGS: dict[str, dict[str, str | None]] = {
    "pytest": {
        "isolation": "-p no:randomly",
        "recorded-order": "-p randomly --randomly-seed={seed}",
        "reverse-order": "-p no:randomly --reverse",
        "serial": "-p no:randomly -p no:xdist",
        "parallel": "-p no:randomly -n {workers}",
        "no-network": "--disable-socket --allow-unix-socket",
    },
    "go": {
        "isolation": "-count=1",
        "recorded-order": "-count=1 -shuffle={seed}",
        "reverse-order": "-count=1 -shuffle={alt_seed}",
        "serial": "-count=1 -p 1 -parallel 1",
        "parallel": "-count=1 -p {workers} -parallel {workers}",
        "no-network": None,
    },
    "cargo-nextest": {
        "isolation": "--test-threads 1",
        "recorded-order": None,
        "reverse-order": None,
        "serial": "--test-threads 1",
        "parallel": "--test-threads {workers}",
        "no-network": None,
    },
    "jest": {
        "isolation": "--runInBand",
        "recorded-order": "--randomize --seed={seed}",
        "reverse-order": "--randomize --seed={alt_seed}",
        "serial": "--runInBand",
        "parallel": "--maxWorkers={workers}",
        "no-network": None,
    },
    "vitest": {
        "isolation": "--no-file-parallelism",
        "recorded-order": "--sequence.shuffle --sequence.seed={seed}",
        "reverse-order": "--sequence.shuffle --sequence.seed={alt_seed}",
        "serial": "--no-file-parallelism",
        "parallel": "--pool=threads --poolOptions.threads.maxThreads={workers}",
        "no-network": None,
    },
    "generic": {},
}

# name -> (base command, extra env, needs runner flag)
MATRIX: tuple[tuple[str, str, dict[str, str], bool], ...] = (
    ("isolation", "test", {}, True),
    ("recorded-order", "suite", {}, True),
    ("reverse-order", "suite", {}, True),
    ("serial", "suite", {}, True),
    ("parallel", "suite", {}, True),
    ("frozen-clock", "test", {}, False),
    ("alt-tz", "test", {"TZ": ALT_TZ}, False),
    ("alt-lang", "test", {"LANG": ALT_LANG, "LC_ALL": ALT_LANG}, False),
    ("no-network", "test", {"http_proxy": "http://127.0.0.1:9", "https_proxy": "http://127.0.0.1:9", "no_proxy": ""}, False),
    ("clean-state", "test", {}, False),
    ("concurrent-self", "test", {}, False),
)

CLASSES = (
    "order-dependent",
    "shared-state-dependent",
    "parallelism-dependent",
    "time-or-timezone-dependent",
    "environment-or-locale-dependent",
    "resource-or-port-dependent",
    "network-dependent",
)

RESIDUAL_CLASS = "nondeterministic-in-isolation"

SILENCING_TOKENS = (
    "@pytest.mark.skip",
    "pytest.skip(",
    "@unittest.skip",
    "@pytest.mark.xfail",
    "t.Skip(",
    "#[ignore]",
    ".skip(",
    "xit(",
    "xdescribe(",
    "@Disabled",
    "@Ignore",
)

RETRY_MARKERS = (
    "flaky",
    "reruns",
    "rerunfailures",
    "rerunFailingTestsCount",
    "retryTimes",
    "retries",
    "retry(",
    "@Retry",
    "RepeatedTest",
    "time.sleep(",
    "sleep(",
    "waitFor(",
    "-count=",
)


def _digest(text: str) -> str:
    normalised = text
    for pattern, token in NOISE:
        normalised = pattern.sub(token, normalised)
    return hashlib.sha256(normalised.encode("utf-8", "replace")).hexdigest()[:16]


def git_commit(cwd: str | None) -> str | None:
    code, out = proc.run("git rev-parse HEAD", cwd=cwd)
    return out.strip() if code == 0 else None


def git_dirty(cwd: str | None) -> bool:
    code, out = proc.run("git status --porcelain", cwd=cwd)
    return bool(out.strip()) if code == 0 else False


def fix_environment(args: argparse.Namespace) -> dict[str, str]:
    """Pin every knob that makes two runs incomparable, then record it."""
    commit = args.commit or git_commit(args.cwd)
    if commit is None:
        if not args.allow_no_vcs:
            raise FalsifyError(
                "no commit SHA available; runs at an unknown revision are not "
                "comparable. Pass --commit or --allow-no-vcs."
            )
        commit = "unversioned"
    fingerprint = {
        "TZ": args.tz,
        "LANG": args.lang,
        "LC_ALL": args.lang,
        "PYTHONHASHSEED": str(args.hashseed),
        "seed": str(args.seed),
        "workers": str(args.workers),
        "commit": commit,
        "dirty": str(git_dirty(args.cwd)).lower(),
    }
    for key in ("TZ", "LANG", "LC_ALL", "PYTHONHASHSEED"):
        os.environ[key] = fingerprint[key]
    if hasattr(time, "tzset"):
        time.tzset()
    print(f"  env pinned: {json.dumps(fingerprint, sort_keys=True)}", file=sys.stderr)
    return fingerprint


def load_record(path: str) -> dict:
    try:
        record = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise FalsifyError(f"unreadable observation record {path}: {exc}") from exc
    if record.get("kind") != "flake-observation":
        raise FalsifyError(f"{path} is not a flake observation record")
    return record


def environment_mismatch(recorded: dict[str, str], current: dict[str, str]) -> list[str]:
    return [key for key in PINNED_KEYS if recorded.get(key) != current.get(key)]


def cmd_observe(args: argparse.Namespace) -> int:
    fingerprint = fix_environment(args)
    runs: list[dict] = []
    signatures: dict[str, int] = {}
    for index in range(args.runs):
        started = time.monotonic()
        code, output = proc.run(
            args.test_cmd, use_shell=args.shell, cwd=args.cwd, timeout=args.timeout
        )
        elapsed = round(time.monotonic() - started, 3)
        signature = None
        if code != 0:
            signature = _digest(output)
            signatures[signature] = signatures.get(signature, 0) + 1
        runs.append({"index": index, "exit": code, "seconds": elapsed, "signature": signature})

    passes = sum(1 for run in runs if run["exit"] == 0)
    fails = len(runs) - passes
    if passes and fails:
        state = "flaky"
    elif args.runs < 2:
        state = "inconclusive"
    elif fails == 0:
        state = "unreproduced-suspect" if args.suspect else "stable-pass"
    else:
        state = "stable-fail"

    record = {
        "kind": "flake-observation",
        "test_id": args.test_id,
        "command": args.test_cmd,
        "environment": fingerprint,
        "runs": runs,
        "passes": passes,
        "fails": fails,
        "distinct_failures": len(signatures),
        "failure_signatures": signatures,
        "verdict": state,
        "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    if args.out:
        pathlib.Path(args.out).write_text(
            json.dumps(record, indent=2, sort_keys=True), encoding="utf-8"
        )

    checks = [
        verdict.check(
            "proven_flaky",
            state == "flaky",
            f"{args.runs} runs at {fingerprint['commit'][:12]}: "
            f"{passes} pass / {fails} fail, {len(signatures)} distinct failure "
            f"signature(s), verdict {state}",
        )
    ]
    return verdict.emit(record, checks)


class Outcome:
    __slots__ = ("name", "available", "exits", "reason", "command", "env")

    def __init__(self, name: str, command: str, env: dict[str, str]) -> None:
        self.name = name
        self.command = command
        self.env = env
        self.available = False
        self.exits: list[int] = []
        self.reason = "not run"

    @property
    def det_fail(self) -> bool:
        return self.available and bool(self.exits) and all(code != 0 for code in self.exits)

    @property
    def det_pass(self) -> bool:
        return self.available and bool(self.exits) and all(code == 0 for code in self.exits)

    @property
    def mixed(self) -> bool:
        return self.available and any(code == 0 for code in self.exits) and any(
            code != 0 for code in self.exits
        )

    def as_dict(self) -> dict:
        return {
            "configuration": self.name,
            "available": self.available,
            "command": self.command,
            "env_delta": self.env,
            "exits": self.exits,
            "result": "fail" if self.det_fail else "pass" if self.det_pass else "mixed" if self.mixed else "unavailable",
            "reason": self.reason,
        }


def build_configurations(args: argparse.Namespace, fingerprint: dict[str, str]) -> list[Outcome]:
    flags = RUNNER_FLAGS[args.runner]
    alt_seed = str((int(fingerprint["seed"]) + 7919) % 100000)
    substitutions = {"seed": fingerprint["seed"], "alt_seed": alt_seed, "workers": fingerprint["workers"]}
    outcomes: list[Outcome] = []
    for name, base, env_delta, needs_flag in MATRIX:
        command = args.test_cmd if base == "test" else args.suite_cmd
        env = dict(env_delta)
        unavailable = None
        if command is None:
            unavailable = f"--suite-cmd not supplied; {name} needs the enclosing suite"
        if needs_flag:
            suffix = flags.get(name)
            if suffix is None:
                unavailable = unavailable or f"runner {args.runner} has no {name} flag"
            elif suffix:
                command = f"{command} {suffix.format(**substitutions)}"
        if name == "frozen-clock":
            if not args.faketime_prefix:
                unavailable = unavailable or "--faketime-prefix not supplied"
            else:
                command = f"{args.faketime_prefix} {command}"
        if name == "clean-state":
            scratch = tempfile.mkdtemp(prefix="flake-clean-")
            env.update({"TMPDIR": scratch, "XDG_CACHE_HOME": scratch, "PYTEST_ADDOPTS": "-p no:cacheprovider"})
        if name == "no-network":
            suffix = flags.get("no-network")
            if suffix:
                command = f"{command} {suffix}"
        if name == "concurrent-self" and command:
            command = (
                f"{command} & _a=$!; {command} & _b=$!; _r=0; "
                "wait $_a || _r=1; wait $_b || _r=1; exit $_r"
            )
        outcome = Outcome(name, command or "", env)
        if unavailable:
            outcome.reason = unavailable
        outcomes.append(outcome)
    return outcomes


def run_configuration(outcome: Outcome, args: argparse.Namespace) -> None:
    if outcome.reason != "not run":
        return
    env = dict(os.environ)
    env.update(outcome.env)
    use_shell = args.shell or outcome.name == "concurrent-self"
    for _ in range(args.repeats):
        code, _out = proc.run(
            outcome.command,
            use_shell=use_shell,
            cwd=args.cwd,
            timeout=args.timeout,
            env=env,
        )
        if code not in (0, 1) and code not in args.fail_codes:
            outcome.reason = f"exit {code} is neither pass nor fail; treated as no evidence"
            outcome.exits = []
            return
        outcome.exits.append(code)
    outcome.available = True
    outcome.reason = "ok"


def discriminate(by_name: dict[str, Outcome]) -> tuple[list[str], dict[str, bool]]:
    iso = by_name["isolation"]
    recorded = by_name["recorded-order"]
    reverse = by_name["reverse-order"]
    serial = by_name["serial"]
    parallel = by_name["parallel"]
    frozen = by_name["frozen-clock"]
    triggers = {
        "order-dependent": iso.det_pass and (recorded.det_fail != reverse.det_fail),
        "shared-state-dependent": iso.det_pass
        and (
            (recorded.det_fail and reverse.det_fail and serial.det_fail)
            or by_name["clean-state"].det_fail
        ),
        "parallelism-dependent": serial.det_pass and parallel.det_fail,
        "time-or-timezone-dependent": (iso.det_pass and by_name["alt-tz"].det_fail)
        or (iso.mixed and frozen.det_pass),
        "environment-or-locale-dependent": iso.det_pass and by_name["alt-lang"].det_fail,
        "resource-or-port-dependent": iso.det_pass and by_name["concurrent-self"].det_fail,
        "network-dependent": iso.det_pass and by_name["no-network"].det_fail,
    }
    return [name for name in CLASSES if triggers[name]], triggers


REPLAY_SOURCE = {
    "order-dependent": ("recorded-order", "reverse-order"),
    "shared-state-dependent": ("recorded-order", "clean-state", "reverse-order"),
    "parallelism-dependent": ("parallel",),
    "time-or-timezone-dependent": ("alt-tz",),
    "environment-or-locale-dependent": ("alt-lang",),
    "resource-or-port-dependent": ("concurrent-self",),
    "network-dependent": ("no-network",),
}


def cmd_classify(args: argparse.Namespace) -> int:
    fingerprint = fix_environment(args)
    if args.record:
        record = load_record(args.record)
        drift = environment_mismatch(record["environment"], fingerprint)
        if drift:
            raise FalsifyError(
                f"recorded environment differs from the current one in {drift}; "
                "re-run observe rather than comparing incomparable runs"
            )
        if record["verdict"] != "flaky":
            raise FalsifyError(
                f"record verdict is {record['verdict']!r}; classify only runs on a proven flake"
            )

    outcomes = build_configurations(args, fingerprint)
    for outcome in outcomes:
        print(f"  configuration {outcome.name}", file=sys.stderr)
        run_configuration(outcome, args)
    by_name = {outcome.name: outcome for outcome in outcomes}

    candidates, triggers = discriminate(by_name)
    residual = by_name["isolation"].mixed
    if len(candidates) == 1:
        classification = candidates[0]
    elif not candidates and residual:
        classification = RESIDUAL_CLASS
    elif len(candidates) > 1:
        classification = "ambiguous"
    else:
        classification = "unclassified"

    replay: dict = {"verified": False, "command": None, "recipe": None}
    if classification == RESIDUAL_CLASS:
        iso = by_name["isolation"]
        replay["command"] = iso.command
        replay["recipe"] = (
            f"run {args.repeats * 2} times under the pinned environment; expect at least one failure"
        )
        result = [
            proc.run(iso.command, use_shell=args.shell, cwd=args.cwd, timeout=args.timeout)[0]
            for _ in range(args.repeats * 2)
        ]
        replay["exits"] = result
        replay["verified"] = any(code != 0 for code in result)
    elif classification in REPLAY_SOURCE:
        for name in REPLAY_SOURCE[classification]:
            if by_name[name].det_fail:
                source = by_name[name]
                replay["command"] = source.command
                replay["env_delta"] = source.env
                replay["recipe"] = f"configuration {name}, {args.replays} consecutive runs, all must fail"
                outcome = rerun.rerun(
                    source.command,
                    repeats=args.replays,
                    use_shell=args.shell or name == "concurrent-self",
                    cwd=args.cwd,
                    timeout=args.timeout,
                    expect="fail",
                )
                replay["exits"] = outcome.exits
                replay["verified"] = outcome.ok
                break

    payload = {
        "test_id": args.test_id,
        "environment": fingerprint,
        "classification": classification,
        "candidates": candidates,
        "triggers": triggers,
        "matrix": [outcome.as_dict() for outcome in outcomes],
        "flipping_configurations": [
            outcome.name for outcome in outcomes if outcome.det_fail or outcome.mixed
        ],
        "replay": replay,
    }
    if args.out:
        pathlib.Path(args.out).write_text(
            json.dumps({"kind": "flake-classification", **payload}, indent=2, sort_keys=True),
            encoding="utf-8",
        )

    checks = [
        verdict.check(
            "single_class",
            classification not in ("ambiguous", "unclassified"),
            f"{classification}"
            + (f", candidates {candidates}" if classification == "ambiguous" else ""),
        ),
        verdict.check(
            "replay_verified",
            bool(replay["verified"]),
            f"{replay['recipe'] or 'no replay recipe derived'} -> exits {replay.get('exits')}",
        ),
    ]
    return verdict.emit(payload, checks)


QUARANTINE_ANNOTATIONS = {
    "pytest": '@pytest.mark.quarantine(owner="{owner}", expires="{expires}", issue="{issue}")',
    "go": 'quarantine.Test(t, quarantine.Owner("{owner}"), quarantine.Expires("{expires}"), quarantine.Issue("{issue}"))',
    "rust": '#[cfg_attr(not(feature = "quarantine"), ignore = "quarantined owner={owner} expires={expires} issue={issue}")]',
    "jest": 'test.concurrent.each([])  // replaced by: describe.quarantine("{owner}", "{expires}", "{issue}", () => { ... })',
    "vitest": 'test("{test_id}", { meta: { quarantine: { owner: "{owner}", expires: "{expires}", issue: "{issue}" } } }, async () => { ... })',
    "junit": '@Tag("quarantine") @QuarantineOwner("{owner}") @QuarantineExpires("{expires}")',
}


def codeowner_for(codeowners: str, target: str) -> str | None:
    owner = None
    for raw in pathlib.Path(codeowners).read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        pattern, owners = parts[0], parts[1:]
        if not owners:
            continue
        candidate = pattern.lstrip("/")
        if fnmatch.fnmatch(target, candidate) or fnmatch.fnmatch(target, candidate.rstrip("/") + "/*"):
            owner = " ".join(owners)
    return owner


def derive_owner(args: argparse.Namespace) -> tuple[str | None, str]:
    if args.owner:
        return args.owner, "--owner"
    if args.codeowners and args.test_file and pathlib.Path(args.codeowners).is_file():
        owner = codeowner_for(args.codeowners, args.test_file)
        if owner:
            return owner, f"CODEOWNERS match in {args.codeowners}"
    if args.test_file:
        code, out = proc.run(f"git log -1 --format=%ae -- {args.test_file}", cwd=args.cwd)
        if code == 0 and out.strip():
            return out.strip().splitlines()[0], "git log last author"
    return None, "no owner derivable"


def lane_verification(args: argparse.Namespace, test_id: str) -> list[dict]:
    checks: list[dict] = []
    text = pathlib.Path(args.ci_file).read_text(encoding="utf-8")
    lines = text.splitlines()
    lane = args.lane_job
    lane_lines = [i + 1 for i, line in enumerate(lines) if re.match(rf"\s*{re.escape(lane)}\s*:", line)]
    checks.append(
        verdict.check("lane_present", bool(lane_lines), f"job {lane!r} declared at {args.ci_file}:{lane_lines}")
    )
    if not lane_lines:
        return checks

    start = lane_lines[0] - 1
    indent = len(lines[start]) - len(lines[start].lstrip())
    end = len(lines)
    for index in range(start + 1, len(lines)):
        stripped = lines[index].strip()
        if stripped and (len(lines[index]) - len(lines[index].lstrip())) <= indent:
            end = index
            break
    block = "\n".join(lines[start:end])

    non_gating = "continue-on-error: true" in block or "allow_failure: true" in block
    checks.append(verdict.check("lane_non_gating", non_gating, "continue-on-error/allow_failure present in the lane"))

    required_by = [
        i + 1
        for i, line in enumerate(lines)
        if lane in line and re.search(r"needs\s*:|\bneeds\b\s*:\s*\[", line) and not (start <= i < end)
    ]
    checks.append(
        verdict.check("lane_not_required", not required_by, f"lane referenced from needs: at lines {required_by}")
    )

    runs_test = test_id in block or args.quarantine_selector in block
    checks.append(
        verdict.check("test_still_executes", runs_test, f"lane command selects {test_id!r} or {args.quarantine_selector!r}")
    )

    silenced: list[str] = []
    if args.test_file and pathlib.Path(args.test_file).is_file():
        source = pathlib.Path(args.test_file).read_text(encoding="utf-8")
        silenced = [token for token in SILENCING_TOKENS if token in source]
    checks.append(
        verdict.check("test_not_silenced", not silenced, f"silencing tokens in {args.test_file}: {silenced}")
    )

    expiry_enforced = "expire" in text.lower() or "quarantine_expiry" in text.lower()
    checks.append(
        verdict.check("expiry_enforced", expiry_enforced, "an expiry-enforcement step is present in the CI file")
    )
    return checks


def cmd_quarantine(args: argparse.Namespace) -> int:
    record = load_record(args.record)
    if record["verdict"] != "flaky":
        payload = {
            "test_id": record["test_id"],
            "action": "refused",
            "reason": f"verdict is {record['verdict']!r}; a suspect is not a flake and is not quarantined",
        }
        return verdict.emit(payload, [verdict.check("proven_flaky", False, payload["reason"])])

    owner, provenance = derive_owner(args)
    expires = (dt.date.today() + dt.timedelta(days=args.expires_days)).isoformat()
    template = QUARANTINE_ANNOTATIONS[args.ecosystem]
    annotation = template.format(
        owner=owner or "UNOWNED",
        expires=expires,
        issue=args.issue or "TBD",
        test_id=record["test_id"],
    )

    payload = {
        "test_id": record["test_id"],
        "action": "propose",
        "ecosystem": args.ecosystem,
        "owner": owner,
        "owner_provenance": provenance,
        "expires": expires,
        "annotation": annotation,
        "applied": False,
        "patch_proposal": {
            "test_file": args.test_file,
            "add_annotation_above": record["test_id"],
            "ci_file": args.ci_file,
            "ci_change": (
                f"move {record['test_id']} into job {args.lane_job!r}: a job that runs the "
                f"quarantine selector {args.quarantine_selector!r}, carries "
                "continue-on-error: true, and is absent from every needs: list; "
                "exclude the same selector from the gating job"
            ),
        },
        "verification_steps": [
            f"{sys.argv[0]} quarantine --record {args.record} --verify ...",
            "confirm the quarantined test appears in the lane's run log, not in its skip list",
        ],
    }

    checks = [
        verdict.check("proven_flaky", True, f"record verdict {record['verdict']}"),
        verdict.check("owner_derived", bool(owner), f"{owner} via {provenance}"),
        verdict.check("expiry_set", True, f"expires {expires} ({args.expires_days} days)"),
    ]
    if args.verify:
        if not args.ci_file:
            raise FalsifyError("--verify requires --ci-file")
        checks.extend(lane_verification(args, record["test_id"]))
    else:
        checks.append(
            verdict.check(
                "lane_verified",
                False,
                "proposal only; re-run with --verify --ci-file after the patch is applied",
            )
        )
    return verdict.emit(payload, checks)


def load_probes(path: str) -> list[dict]:
    entries = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    if not isinstance(entries, list) or not entries:
        raise FalsifyError(f"{path} must be a non-empty JSON list of probe objects")
    for entry in entries:
        missing = {"file", "find", "replace"} - set(entry)
        if missing:
            raise FalsifyError(f"probe entry missing {sorted(missing)}: {entry}")
    return entries


def scan_diff_for_retries(text: str, exempt: str | None) -> list[str]:
    findings: list[str] = []
    current = ""
    for line in text.splitlines():
        if line.startswith("+++ "):
            current = line[4:].strip().removeprefix("b/")
            continue
        if not line.startswith("+") or line.startswith("+++"):
            continue
        if exempt and current and pathlib.PurePath(current).name == pathlib.PurePath(exempt).name:
            continue
        for marker in RETRY_MARKERS:
            if marker in line:
                findings.append(f"{current}: {line.strip()[:120]}")
                break
    return findings


def cmd_verify_fix(args: argparse.Namespace) -> int:
    fingerprint = fix_environment(args)
    record = load_record(args.record)
    drift = environment_mismatch(record["environment"], fingerprint)

    checks = [
        verdict.check(
            "environment_match",
            not drift,
            f"pinned knobs differ in {drift}" if drift else "recorded and current environments agree",
        )
    ]
    if drift:
        return verdict.emit({"test_id": record["test_id"], "environment": fingerprint}, checks)

    replay_cmd = args.replay_cmd or record["command"]
    fixed = rerun.rerun(
        replay_cmd,
        repeats=args.repeats,
        use_shell=args.shell,
        cwd=args.cwd,
        timeout=args.timeout,
        expect="pass",
    )
    checks.append(
        verdict.check(
            "reproducer_fixed",
            fixed.ok,
            f"recorded reproducer, {fixed.runs} consecutive runs, exits {fixed.exits}",
        )
    )

    probes = load_probes(args.probe_spec) if args.probe_spec else []
    results = []
    for entry in probes:
        outcome = probe.probe_patch(
            target_file=entry["file"],
            find=entry["find"],
            replace=entry["replace"],
            artifact_cmd=args.test_cmd,
            expect="fail",
            use_shell=args.shell,
            cwd=args.cwd,
            timeout=args.timeout,
        )
        results.append(
            {
                "label": entry.get("label", entry["find"]),
                "ok": outcome.ok,
                "artifact_exit": outcome.artifact_exit,
                "detail": outcome.detail,
            }
        )
    blind = [item["label"] for item in results if not item["ok"]]
    checks.append(
        verdict.check(
            "non_neutering",
            bool(results) and not blind,
            "no probes supplied; non-neutering cannot be proven without at least one"
            if not results
            else f"{len(results)} probes, still-killed {len(results) - len(blind)}, now-invisible {blind}",
        )
    )

    diff_text = ""
    if args.diff_file:
        diff_text = pathlib.Path(args.diff_file).read_text(encoding="utf-8")
    elif args.diff_cmd:
        _code, diff_text = proc.run(args.diff_cmd, use_shell=args.shell, cwd=args.cwd)
    retries = scan_diff_for_retries(diff_text, args.test_file)
    checks.append(
        verdict.check(
            "no_retries_in_green_tests",
            not retries,
            f"retry/sleep markers added outside {args.test_file}: {retries}"
            if retries
            else "no retry, rerun, or sleep added outside the target test",
        )
    )

    runtime = None
    if args.suite_cmd:
        started = time.monotonic()
        proc.run(args.suite_cmd, use_shell=args.shell, cwd=args.cwd, timeout=args.timeout)
        runtime = round(time.monotonic() - started, 2)
    within = runtime is None or args.budget_seconds is None or runtime <= args.budget_seconds
    checks.append(
        verdict.check(
            "within_runtime_budget",
            within,
            f"suite {runtime}s against budget {args.budget_seconds}s"
            if runtime is not None
            else "no --suite-cmd supplied; runtime budget not measured",
        )
    )

    payload = {
        "test_id": record["test_id"],
        "environment": fingerprint,
        "replay_cmd": replay_cmd,
        "probe_results": results,
        "retry_findings": retries,
        "suite_seconds": runtime,
    }
    return verdict.emit(payload, checks)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="flake_probe.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--cwd", default=None)
    parser.add_argument("--shell", action="store_true", help="Run commands through a shell.")
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument("--tz", default="UTC")
    parser.add_argument("--lang", default="C.UTF-8")
    parser.add_argument("--hashseed", default="0")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--commit", default=None)
    parser.add_argument("--allow-no-vcs", action="store_true")
    parser.add_argument("--test-id", default="unnamed-test")

    sub = parser.add_subparsers(dest="command", required=True)

    observe = sub.add_parser("observe", help="Prove or reject the flaky claim.")
    observe.add_argument("--test-cmd", required=True)
    observe.add_argument("--runs", type=int, default=10)
    observe.add_argument("--out")
    observe.add_argument("--suspect", action="store_true", help="Input came from a CI failure, not a local reproduction.")
    observe.set_defaults(func=cmd_observe)

    classify = sub.add_parser("classify", help="Run the discrimination matrix.")
    classify.add_argument("--test-cmd", required=True)
    classify.add_argument("--suite-cmd")
    classify.add_argument("--record")
    classify.add_argument("--runner", choices=sorted(RUNNER_FLAGS), default="generic")
    classify.add_argument("--repeats", type=int, default=3)
    classify.add_argument("--replays", type=int, default=3)
    classify.add_argument("--faketime-prefix")
    classify.add_argument("--fail-codes", type=int, nargs="*", default=[])
    classify.add_argument("--out")
    classify.set_defaults(func=cmd_classify)

    quarantine = sub.add_parser("quarantine", help="Emit a non-silencing quarantine proposal.")
    quarantine.add_argument("--record", required=True)
    quarantine.add_argument("--ecosystem", choices=sorted(QUARANTINE_ANNOTATIONS), required=True)
    quarantine.add_argument("--test-file")
    quarantine.add_argument("--owner")
    quarantine.add_argument("--codeowners", default="CODEOWNERS")
    quarantine.add_argument("--issue")
    quarantine.add_argument("--expires-days", type=int, default=30)
    quarantine.add_argument("--ci-file")
    quarantine.add_argument("--lane-job", default="quarantined-tests")
    quarantine.add_argument("--quarantine-selector", default="quarantine")
    quarantine.add_argument("--verify", action="store_true")
    quarantine.set_defaults(func=cmd_quarantine)

    verify = sub.add_parser("verify-fix", help="Assurances 4 and 5 for a deflaking fix.")
    verify.add_argument("--record", required=True)
    verify.add_argument("--test-cmd", required=True)
    verify.add_argument("--replay-cmd")
    verify.add_argument("--probe-spec", help="JSON list of {file, find, replace, label} mutants.")
    verify.add_argument("--repeats", type=int, default=20)
    verify.add_argument("--suite-cmd")
    verify.add_argument("--budget-seconds", type=float)
    verify.add_argument("--diff-cmd", default="git diff")
    verify.add_argument("--diff-file")
    verify.add_argument("--test-file")
    verify.set_defaults(func=cmd_verify_fix)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except FalsifyError as exc:
        print(f"flake-triage error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
