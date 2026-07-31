---
name: mutation-harden
description: Close mutation-testing survivors by writing verified kill-tests. Use when a mutation gate fails, when a mutmut/gremlins/Stryker/cargo-mutants/PIT report shows survived or no_tests mutants, or when adding a file to a mutation perimeter. NOT for raising line coverage, writing feature tests, or E2E/UI QA.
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
  falsify.filter: mutant-transition
---
<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Mutation Harden

Turn surviving mutants into killed mutants, with every generated test carrying
machine-verified assurances before it is proposed.

This skill exists because in a repository already at 100% line and branch
coverage, coverage is an exhausted signal. Surviving mutants are the only
remaining measurement of test-suite strength, and closing them is high-effort,
low-risk, immediately verifiable work.

## The contract

A test produced by this skill is proposed to the user **only** when all five
checks below pass. These are boolean guarantees, not aspirations. They are
enforced by `scripts/assurance.py`, not by judgement.

| # | Assurance | Meaning |
|---|-----------|---------|
| 1 | Buildable | The test file collects/compiles with no syntax errors or missing imports. |
| 2 | Passing | The test passes against unmutated source. |
| 3 | Non-flaky | The test passes `N` consecutive runs (default 3), including one run under a different random seed when the suite randomises order. |
| 4 | Hardening | Re-running the scoped mutation gate shows the **specific target mutant** transition `survived -> killed`. |
| 5 | Non-regressive | No other mutant regresses, the mutation score does not decrease, and coverage does not decrease. |

A candidate that fails any check after at most **3** regeneration attempts is
**discarded and reported**. Discarding is a successful outcome of this skill.
Silently keeping an unverified test is a failure.

## Phase 0 - Profile the repository

Never assume the toolchain. Learn it, then state what you learned in one short
block before doing anything else.

Read, in this order, whichever exist:

1. Project mutation docs: `MUTATION_PATTERNS.md`, `docs/mutation*.md`,
   `docs/*survivors*.md`, `docs/MUTATION_EXEMPTIONS.md`, `docs/TESTING.md`.
2. Engine config: `[tool.mutmut]` in `pyproject.toml`, `stryker.config.*`,
   `ci/mutation_gate.py`, `Makefile` targets matching `mutation`, `.mutation*`.
3. Exemption ledger: `mutation_equivalents.toml`, `*equivalents*.toml`, or
   in-source `# pragma: no mutate` / `#[mutants::skip]` / `// mutant:skip`.
4. Two or three existing test files adjacent to the target, to learn the
   framework, mocking library, fixture style, naming convention, and import
   layout actually used here.

Record and report: engine, scoped-run command, results-reading command,
exemption mechanism, test conventions, and any repository-specific forbidden
actions found in the docs. See `references/engines.md` for per-engine specifics.

If the repository documents its own mutant taxonomy or kill patterns, **those
take precedence** over `references/kill-patterns.md` in this skill.

## Phase 1 - Scope the run

Refuse to run the whole project. Whole-project mutation runs take tens of
minutes, block parallel work, and in large perimeters can crash the runner.

Require one of:

- a single source file,
- a single package or directory,
- the set of perimeter files changed against a base ref.

Run the scoped gate and record the **baseline**: `total`, `killed`, `survived`,
`no_tests`, `timeout`, `skipped`, `score`. Persist it to a temp file; phases 4
and 6 compare against it.

If the scoped run exceeds ~10 minutes, narrow the scope and say so.

## Phase 2 - Triage every survivor, then stop

Write no test code in this phase. Classify every non-killed mutant into exactly
one bucket:

| Bucket | Definition | Action |
|--------|-----------|--------|
| `TEST` | A real gap. Some input distinguishes mutant from original, and no test supplies it. | Phase 4 writes a kill-test. |
| `EQUIV` | No input can distinguish mutant from original. | Phase 3 judges it; a human signs off. |
| `REMOVE` | The mutated code is unreachable or dead. | Propose deleting the code. Do not test dead code into existence. |
| `INFRA` | Status is `no_tests`, `skipped`, `timeout`, or `not_checked`. | Do **not** write a test. Fix the binding. |

`INFRA` is the bucket most often misdiagnosed. A `no_tests` result almost never
means "no test exists" - it means the covering suite is not bound to the mutant,
typically because the suite is missing from the engine's test-selection list, the
module path does not match the imported module name, or the test process is
crashing in a forked worker. Writing new tests will not change the status.
Diagnose the binding first; `references/engines.md` lists the known causes per engine.

Emit the triage table using `assets/triage.schema.json`, then **stop and ask
the user to approve the plan** before writing any test. Prioritisation is a
human decision: the highest-count bucket is rarely the highest-value one.

## Phase 3 - Equivalence judging (two stages, never self-approving)

Stage 1 is a deterministic pre-filter; stage 2 is a judge. Running the judge
without the pre-filter roughly halves its recall.

**Stage 1 - mechanical.** Reject as trivially equivalent only when provable:
normalised mutant source is byte-identical to the original; the mutation is
confined to a type-erasure no-op (`typing.cast`, `as` casts); the mutation only
alters a default argument that every call site overrides; the mutation only
alters a string that no assertion or control-flow path reads.

**Stage 2 - adversarial judge.** For each remaining candidate, the task is to
**disprove** equivalence: construct a concrete input, state, or interleaving
under which mutant and original observably differ. If such a witness is found,
the mutant moves to `TEST` and Phase 4 uses that witness as the test input. Only
when no witness can be constructed is it proposed as equivalent. See
`references/equivalence-judge.md`.

**Hard boundary.** This skill never writes to the exemption ledger, never adds a
`# pragma: no mutate`, and never edits mutation config or thresholds. It emits
proposed entries, each with the fields the repository's ledger requires, for a
human to apply. An agent that can widen its own exemption list can pass any
gate; that path stays closed.

## Phase 4 - Write kill-tests

Work one mutant at a time, in the order approved in Phase 2.

1. Read `references/kill-patterns.md` for the recipe matching the mutant's operator class.
   Generic "write a test that kills this mutant" instructions produce redundant
   test bloat; operator-specific recipes do not.
2. Write the test in the conventions learned in Phase 0. It must fail on the
   mutant and pass on the original.
3. Run `scripts/assurance.py` for that mutant. Do not self-assess.
4. On failure, read the verdict, regenerate, retry. After 3 attempts, discard
   the candidate and record the reason.

### Forbidden actions

These are the observed failure modes of LLM-written mutation tests. Violating
any of them invalidates the change:

- Do not modify implementation/source code. Only test files may change.
- Do not modify mutation config, thresholds, exemption ledgers, or CI files.
- Do not add `# pragma: no mutate`, `#[mutants::skip]`, or equivalent.
- Do not weaken, skip, xfail, or delete an existing test to make a run pass.
- No wildcard imports. No unused imports left behind.
- No tautological assertions (`assert x == x`, `obj.equals(obj)`, asserting a
  literal you just constructed).
- No banner or narration comments (`# ===== NEW TESTS TO KILL MUTANTS =====`).
  Comment only a non-obvious constraint, never the task.
- No `print`-based verification. Every check is an assertion.
- Do not assert on the mutant's identifier or on any mutation-tool internals.

## Phase 5 - Anti-bloat

Before proposing anything:

1. If two new tests kill the same mutant and nothing else, keep one.
2. For each new test, delete it, re-run the scoped gate, and confirm the score
   drops. A test that does not change the score is not load-bearing - drop it.
3. Default budget: one test per mutant. Exceeding it requires a stated reason.

## Phase 6 - Verify and report

1. Re-run the scoped gate from a clean state.
2. Run the repository's formatter, linter, and type-checker on the new test
   files only.
3. Report:
   - before/after `total`, `killed`, `survived`, `no_tests`, `score`;
   - per-mutant outcome: killed / discarded (with reason) / proposed-equivalent
     (awaiting sign-off) / infra-blocked (with the binding defect);
   - every file touched;
   - the exact command a reviewer can run to reproduce the result.

Never report completion from a projected or remembered score. Report only what
the final run printed.

## Stop conditions

Stop and hand back, with findings, when any of these hold:

- Two consecutive iterations produce no score improvement.
- The score plateaus well below target on one file. This is usually a **design**
  finding: a unit with too many responsibilities cannot be hardened by adding
  tests. Report it as a refactor candidate rather than continuing.
- More than half the remaining survivors land in `INFRA`. The binding is broken;
  fixing it is a different task with a different diff.
- Killing a mutant would require asserting behaviour that is not specified
  anywhere. Escalate: the specification gap is the finding.

## Out of scope

Raising line or branch coverage; writing tests for new features; E2E, UI, or
browser QA; performance and load testing; security review. Those belong to other
skills. This skill only converts surviving mutants into killed mutants.

## Supporting files

| File | Read when |
|------|-----------|
| `references/engines.md` | Phase 0/1 - engine commands, result parsing, known binding defects. |
| `references/kill-patterns.md` | Phase 4 - operator-specific kill recipes per language. |
| `references/equivalence-judge.md` | Phase 3 - pre-filter rules and the adversarial judge protocol. |
| `scripts/assurance.py` | Phase 4 - the five-check filter. Run it; do not reimplement it. |
| `assets/triage.schema.json` | Phase 2 - triage output shape. |
