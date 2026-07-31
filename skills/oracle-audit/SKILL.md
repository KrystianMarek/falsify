---
name: oracle-audit
description: Find and repair or delete tests that cannot fail. Use when a suite has tests with zero assertions, tautological assertions, mock-call-only assertions, swallowed exceptions, snapshot-only checks, or unlinked skips, or when asked to verify that tests are empirically discriminating. NOT for raising coverage, writing new feature tests, or E2E/UI QA.
allowed-tools:
  - Read
  - Grep
  - Glob
  - Execute
  - TodoWrite
license: Apache-2.0
metadata:
  falsify.suite: falsify
  falsify.version: "1.0.0"
  falsify.filter: vacuous-test-detection
---
<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Oracle Audit

Find tests that cannot fail, and prove it before proposing anything.

The governing idea: **a test that cannot fail is worse than no test**, because
it counts toward the green bar without contributing to it. It is the test-level
analogue of `test-gate-audit`'s vacuous-gate thesis, one level down. That skill
asks whether a gate can fail; this one asks whether a test can fail.

Two independent machine checks, in order of cost: a static scan that flags
candidates cheaply, and a dynamic check that confirms or refutes each one by
mutation attribution. The static scan is heuristic. The dynamic check is the
verdict.

This skill never auto-deletes. It proposes, with evidence, and a deletion guard
proves the proposal is safe.

## Phase 1 - Scan (static, cheap)

Run `scripts/vacuity.py scan <path>` to flag candidates. It uses `ast` for
Python and conservative regex plus brace tracking for TypeScript, JavaScript,
Go, Java, Kotlin and C#. Non-Python findings carry `"confidence": "heuristic"`;
confirm every hit by reading the file, exactly as `test-gate-audit` does with
`gate_inventory.py`.

The detectors are catalogued in `references/smells.md`. The high-yield ones:

| Detector | What it catches |
|----------|-----------------|
| V1 | zero assertions in the body |
| V2 | `assert True`, `expect(true).toBe(true)`, self-comparison |
| V3 | assertions only on mock call counts, no SUT state |
| V4 | `try/except: pass` or `catch {}` swallowing the assertion |
| V10 | the only effect is `print` / `console.log` / `fmt.Println` |

Treat the output as a candidate list, not a verdict. A test flagged V1 that
delegates assertions to a shared helper is not vacuous; resolve the helper
before classifying.

## Phase 2 - Attribute (dynamic, the real oracle)

For each candidate, prove whether it can fail. The oracle is per-test mutation
attribution: for test T, take the mutants on the lines T covers. If no mutant
covered by T is killed by T, then T is empirically vacuous.

Two paths, chosen by engine. See `references/attribution.md` for the per-engine
commands and output formats.

| Path | Engines | Cost |
|------|---------|------|
| Native attribution | PIT, Stryker, custom | one run |
| Poison fallback | mutmut, cosmic-ray, cargo-mutants, gremlins | one run per (test, function) pair |

**Native attribution.** Run the engine with its matrix reporter and feed the
report to `scripts/vacuity.py attribute --engine <name> --results <file>`. The
script builds a per-test map of covered and killed mutants and emits a verdict
per test.

**Poison fallback.** Write a JSON spec naming the test, its run command, and one
injection per covered function. Feed it to `scripts/vacuity.py attribute --poison
--spec <file>`. The script runs the test green-first, then applies each
injection via `probe.probe_patch`, requires failure, and always restores the
file. A test is `discriminating` if at least one injection is detected, and
`vacuous` if none are.

A `no_coverage` verdict is not vacuity. It usually means the test is not bound
to the mutated module, the same binding defect `mutation-harden` diagnoses as
the `INFRA` bucket. Fix the binding before declaring the test vacuous.

## Phase 3 - The deletion guard

Never auto-delete. Every deletion proposal must pass all three checks below,
enforced by `scripts/vacuity.py guard`. The guard excises the test into a
backup, runs the suite, measures coverage and mutation score, and restores the
file in a `finally` block. The tree is never left modified.

| Check | Requirement | Failure mode |
|-------|-------------|--------------|
| Suite green | the suite passes without the test | the test was load-bearing for collection; REPAIR |
| Coverage not decreased | line AND branch coverage do not drop | the test uniquely covers a line; downgrade DELETE to REPAIR and name the line |
| Mutation score not decreased | the score does not drop | the test kills a mutant nothing else kills; downgrade DELETE to REPAIR |

This guard is the whole safety story. A test that is statically vacuous and
dynamically vacuous but uniquely covers a line is not purely vacuous: it is a
coverage test pretending to be a behaviour test. The guard catches this and
downgrades the verdict from DELETE to REPAIR.

Run it:

```
vacuity.py --shell guard \
  --test-file <path> --test <name> \
  --suite-cmd '<suite command>' \
  --coverage-cmd '<coverage command generating JSON>' \
  --coverage-json coverage.json \
  --engine <name> --status-file <mutation results>
```

The guard verifies the file is byte-identical after restoration and reports
`tree_restored` as an explicit check.

## Phase 4 - Report

Use `assets/report-template.md`. Every finding carries: the detector, the
evidence, the dynamic verdict, the guard result, and the proposed action
(DELETE / REPAIR / KEEP).

Severity follows `test-gate-audit`'s model:

| Severity | Meaning |
|----------|---------|
| `critical` | the test cannot fail, and it is the sole test for a security-relevant or headline behaviour |
| `high` | the test cannot fail, or its oracle is a mock interaction unrelated to SUT state |
| `medium` | the test can fail but its oracle is weak (snapshot, log output, freshly constructed non-null) |
| `low` | maintainability defect (assertion roulette, eager test) that does not imply vacuity |

Close with a "what this suite genuinely verifies" paragraph: the tests that are
discriminating and the mutant each one kills. The honest list is usually shorter
than the assumed one.

## Phase 5 - Repair

For every REPAIR verdict, the fix is concrete: add an assertion on the
observable outcome the test's name claims to verify. The detector catalogue in
`references/smells.md` names the fix for each detector. Do not invent assertions
the specification does not support; if the test's stated purpose cannot be
asserted, the specification gap is the finding.

## Out of scope

Raising line or branch coverage; writing tests for new features; E2E, UI, or
browser QA; performance and load testing; security review. Those belong to other
skills. This skill finds tests that cannot fail and proves the finding.

## Relationship to sibling skills

| Skill | Relationship |
|-------|-------------|
| `test-gate-audit` | audits whether CI gates can fail; this skill audits whether tests can fail. Same thesis, one level down. |
| `mutation-harden` | closes surviving mutants by writing kill-tests; this skill finds tests that kill nothing. Complementary: a vacuous test is a `no_tests` mutant waiting to be diagnosed. |

## Evidence

| Source | Relevance |
|--------|-----------|
| arXiv:2410.10628 | LLM-generated tests carry Assertion Roulette, Eager Test and Duplicate Assert at high rates. |
| arXiv:2504.07277 | Agentic LMs hunting test smells. |
| arXiv:2506.07594 | LLMs detecting test smells; results are LLM-judged, which is why this skill's verdict rests on the dynamic check. |
| arXiv:2309.02395 | the gap between coverage and mutation score. |
| Papadakis et al., ICSE 2018 | mutation scores correlate with real fault detection more strongly than coverage. https://dl.acm.org/doi/10.1145/3180155.3180183 |

## Supporting files

| File | Purpose |
|------|---------|
| `references/smells.md` | The vacuous-test detector catalogue (V1-V16). |
| `references/attribution.md` | Per-engine mutation attribution commands and the poison fallback protocol. |
| `scripts/vacuity.py` | Static scan, dynamic attribution, and the deletion guard. |
| `assets/report-template.md` | Output structure. |
