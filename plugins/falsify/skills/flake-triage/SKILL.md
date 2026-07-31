---
name: flake-triage
description: Prove a test is flaky, classify why, quarantine it without silencing it, and prove any deflaking fix did not neuter the test. Use when a test fails intermittently, CI reports a flake, a rerun-based detector flags a test, or a deflake fix needs verification. NOT for writing new tests, performance tuning, or fixing the root cause of a deterministic failure.
allowed-tools:
  - Read
  - Grep
  - Glob
  - Execute
  - Edit
  - Create
  - TodoWrite
license: Apache-2.0
metadata:
  falsify.suite: falsify
  falsify.version: "1.0.0"
  falsify.filter: non-neutering
---
<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Flake Triage

Prove a test is flaky, classify why, quarantine it without silencing it, and
prove any deflaking fix did not neuter the test.

This skill exists because flaky tests erode trust in CI, and the dominant
industry response, detect-and-quarantine, stops before the part that matters:
proving the fix actually fixed the cause rather than removing the check. Every
commercial flaky-test product marks a test flaky and moves on. This skill
requires evidence at every step and rejects a fix that merely silences the
symptom.

## The contract

A quarantine is proposed, and a deflaking fix is accepted, only when all five
assurances below hold. They are enforced by `scripts/flake_probe.py`, not by
judgement.

| # | Assurance | Meaning |
|---|-----------|---------|
| 1 | Proven flaky | At a fixed commit and fixed environment, at least one PASS and one FAIL observed across N runs. A single CI failure that has not been reproduced is a *suspect*, not a flake. |
| 2 | Classified with a replayable reproducer | Exactly one class from the discrimination matrix, and the replay recipe actually replays when run, not merely plausibly. |
| 3 | Quarantine is non-silencing | The annotation keeps the test executing in a non-gating lane. Not skip, not xfail without run, not deleted. Carries an expiry date and an owner. Verified by re-parsing the CI configuration. |
| 4 | Fix is non-neutering | After a deflake fix, the recorded failing seed or order passes M consecutive times, AND the test still kills the mutants it killed before the fix. |
| 5 | Non-regressive | Suite runtime stays within budget, and no retry counts, reruns, or sleeps are added to tests that were already green. |

Assurance 4 is the differentiator. It blocks the classic fixes of deleting the
assertion, widening a tolerance to infinity, adding `sleep()` plus a bare
`except`, or converting an assertion into a log line. A fix that removes the
test's ability to fail is not a fix.

## Phase 0 - Pin the environment

Every run is incomparable unless the environment is fixed. Record and pin:

| Knob | How | Why |
|------|-----|-----|
| commit SHA | `git rev-parse HEAD` | A flake at one revision is not evidence at another |
| TZ | `--tz` (default UTC) | Timezone-dependent tests flip on timezone |
| LANG, LC_ALL | `--lang` (default `C.UTF-8`) | Locale-dependent formatting and sorting |
| PYTHONHASHSEED | `--hashseed` (default 0) | Dict and set iteration order in CPython |
| random seed | `--seed` | Test randomisation and faker seeds |
| worker count | `--workers` | Parallelism-dependent flakes are worker-count sensitive |

`flake_probe.py observe` records the fingerprint and refuses to compare runs
whose recorded environment differs. A dirty working tree is recorded but not
blocked; the agent should state this.

## Phase 1 - Observe

Run `observe` to execute the test N times under the pinned environment.

```bash
python3 scripts/flake_probe.py observe \
  --test-cmd "pytest -x tests/test_thing.py::test_foo" \
  --runs 20 --allow-no-vcs --out /tmp/observation.json
```

The verdict is:

| Verdict | Condition |
|---------|-----------|
| `flaky` | at least one PASS and one FAIL observed |
| `stable-pass` | all PASS, N >= 2 |
| `stable-fail` | all FAIL |
| `inconclusive` | N < 2, or no outcome recorded |

A test that failed once in CI and has not been reproduced is a **suspect**.
Pass `--suspect` so the verdict reads `unreproduced-suspect` rather than
`stable-pass`. Never label a suspect as a flake. The skill maintains this
distinction throughout: a suspect is not quarantined, not classified, and not
fixed.

## Phase 2 - Classify

Run `classify` to execute the discrimination matrix.

```bash
python3 scripts/flake_probe.py classify \
  --test-cmd "pytest -p no:randomly tests/test_thing.py::test_foo" \
  --suite-cmd "pytest tests/" --runner pytest \
  --record /tmp/observation.json --out /tmp/classification.json
```

The matrix runs the test under each configuration below and records the exit
codes. A configuration that flips the result to deterministic failure is the
discriminating evidence.

| Configuration | What it varies |
|---------------|----------------|
| isolation | test alone, no randomisation |
| recorded-order | the suite under the recorded seed |
| reverse-order | the suite under a different seed or reversed |
| serial | suite with one worker |
| parallel | suite with N workers |
| frozen-clock | clock frozen via faketime |
| alt-tz | different timezone |
| alt-lang | different locale |
| no-network | network blocked |
| clean-state | clean temp dir and cache |
| concurrent-self | two copies of the test concurrently |

See `references/classification.md` for the full taxonomy, the iDFlakies
order-dependency sub-cases (victim, polluter, brittle, state-setter), and the
correct fix versus the neutering fix that assurance 4 must reject.

The classifier names exactly one class. When the evidence supports more than
one, it reports `ambiguous` with the candidate set rather than guessing. See
`references/runners.md` for the exact flags per language.

## Phase 3 - Quarantine

Run `quarantine` to emit a non-silencing annotation as a **patch proposal**,
never applied automatically.

```bash
python3 scripts/flake_probe.py quarantine \
  --record /tmp/observation.json --ecosystem pytest \
  --test-file tests/test_thing.py --codeowners CODEOWNERS \
  --issue FAL-42 --verify --ci-file .github/workflows/ci.yml
```

The proposal carries:

- the annotation text (see `assets/quarantine-templates.md` per ecosystem);
- an owner derived from CODEOWNERS or, failing that, git blame on the test
  file;
- an expiry date, default 30 days, after which the quarantine must be renewed
  or the test removed;
- the CI change that moves the test to a non-gating lane while keeping it
  running, and excludes it from the gating job.

With `--verify`, the script re-reads the CI configuration and confirms:

1. the lane job exists and carries `continue-on-error` or `allow_failure`;
2. the lane is absent from every `needs:` list;
3. the lane's command selects the quarantined test;
4. the test source contains no silencing tokens (`skip`, `xfail`, `@Ignore`);
5. an expiry-enforcement step is present.

A quarantine that silences the test is a finding, not a fix.

## Phase 4 - Verify a deflaking fix

This is the assurance that every other product omits.

```bash
python3 scripts/flake_probe.py verify-fix \
  --record /tmp/observation.json \
  --test-cmd "pytest -x tests/test_thing.py::test_foo" \
  --probe-spec /tmp/probes.json --repeats 20 \
  --suite-cmd "pytest tests/" --budget-seconds 120 \
  --test-file tests/test_thing.py
```

`--probe-spec` is a JSON list of mutant probes. Each probe specifies a
`file`, a `find` string, a `replace` string, and an optional `label`. The
script injects the mutant, runs the test, and asserts the test fails. It
always restores the file in a `finally` block. The probe set should be the
assertions and tolerances the fix touched: if the fix deleted an assertion,
the probe restores it and the test must fail.

The fix is accepted only when:

- the recorded failing seed or order passes M consecutive times (assurance 4,
  part 1);
- every probe still kills the test (assurance 4, part 2);
- no retry, rerun, or sleep markers are added outside the target test
  (assurance 5);
- the suite runtime is within budget (assurance 5).

A fix that deletes the assertion, widens a tolerance, or adds a blanket
`except` will pass part 1 and fail part 2. That rejection is a successful
outcome.

## Forbidden actions

- Do not label a test flaky without observing both outcomes at a fixed commit.
- Do not apply the quarantine patch automatically. It is a proposal.
- Do not silence a quarantined test: no `skip`, no `xfail` without run, no
  deletion, no comment-out.
- Do not accept a deflaking fix without running the non-neutering probes.
- Do not add retry counts, reruns, or sleeps to green tests to paper over a
  flake elsewhere.
- Do not modify the test's assertions or tolerances as part of a fix without a
  probe that proves the original assertion still fails when violated.
- Do not compare runs whose recorded environment differs.

## Out of scope

Writing new tests; fixing the root cause of a deterministic failure;
performance tuning; security review; CI infrastructure changes beyond the
quarantine lane. Those belong to other skills or to a human.

## Evidence

| Source | Figure |
|--------|--------|
| Atlassian, *Taming Test Flakiness: Flakinator*, Dec 2025 | 350M test executions/day; 21% of Jira frontend master build failures flaky; ~15% backend; >150,000 developer hours/year; 7,000 unique flaky tests found in one quarter; retry-based detection reached 81% for some products |
| Google, *Flaky Tests at Google*, 2016 | 16% of test failures are flaky |
| Microsoft Research | 13% of test failures are flaky |
| iDFlakies | order-dependency taxonomy and framework |
| JS-TOD, *order-dependency detection for Jest*, Sci. Comput. Program. 2026 | order-dependency detection for Jest |
| arXiv:2510.26171 | prioritising potential order-dependent flaky tests to reduce re-runs |
| arXiv:2605.21677 | a dataset of reproducible flaky-test failures, usable to validate this skill itself |
| Zampetti/Parnin et al., systematic review | https://www.sciencedirect.com/science/article/pii/S0164121223002327 |

TestDino, reproto, Mergify and similar vendor content is marketing; usable for
tool inventory but not for numbers.

## Supporting files

| File | Read when |
|------|-----------|
| `references/classification.md` | Phase 2 - the class taxonomy, iDFlakies sub-cases, correct fix versus neutering fix |
| `references/runners.md` | Phase 1/2 - exact randomisation and isolation flags per language |
| `assets/quarantine-templates.md` | Phase 3 - non-silencing annotations and CI lane changes per ecosystem |
| `scripts/flake_probe.py` | All phases - the four-subcommand filter. Run it; do not reimplement it |
