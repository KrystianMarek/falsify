---
name: test-gate-audit
description: Audit whether a repository's declared quality gates are actually enforced, and find gates that cannot fail. Use when asked to review CI quality enforcement, verify coverage/mutation/lint thresholds are real, check docs against actual gate config, or compare gate posture between sibling repositories. NOT for writing tests or fixing failing builds.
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
  falsify.filter: evidence-of-failability
---
<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Test Gate Audit

Find the gap between what a repository *claims* to enforce and what its CI
*actually* enforces.

The governing idea: **a gate that cannot fail is worse than no gate**, because
it buys confidence without providing it. A configured-but-never-invoked coverage
threshold, a perf budget that exits 0 when its baseline is missing, and a
mutation run that scopes to zero mutants all report green forever.

This skill is read-only by default. It produces findings, not fixes.

## Phase 1 - Inventory (mechanical)

Run `scripts/gate_inventory.py` to collect evidence. It extracts, without
judgement:

- every CI job and every shell command each job runs, from
  `.github/workflows/*.yml`, `.gitlab-ci.yml`, and equivalents;
- every declared threshold found in `pyproject.toml`, `package.json`,
  `vitest.config.*`, `jest.config.*`, `stryker.config.*`, `Cargo.toml`,
  `Makefile`, `*.csproj`, and `.pre-commit-config.yaml`;
- pre-commit hook stages, so manual-only hooks are visible;
- `continue-on-error`, `|| true`, and `if:` guards on gating steps.

Treat its output as evidence, not as a verdict. It is heuristic; confirm every
finding by reading the file.

## Phase 2 - Build the enforcement matrix

For every declared gate, answer three questions and record the evidence:

| Question | Evidence required |
|----------|-------------------|
| Is it declared? | file + line of the threshold |
| Is it invoked? | the CI job and exact command that runs it |
| Can it fail? | the mechanism by which a violation produces a non-zero exit |

Any gate missing an answer to question 2 or 3 is a finding.

## Phase 3 - Run the vacuous-pass detectors

Work through `references/detectors.md` in order. It enumerates the ways a gate silently
stops gating. The highest-yield ones in practice:

1. A threshold configured in a test-runner config that CI never triggers,
   because the CI step invokes the non-coverage script variant.
2. A coverage `source`/`--cov` path that only resolves from one working
   directory, so the same command enforces nothing from the repository root.
3. A config file with a threshold that the tool never loads, because the tool
   resolves a different config file at that invocation path.
4. Scoped runs that pass on an empty selection: zero mutants, zero collected
   tests, an empty file glob, or a marker deselect that removes everything.
5. A missing baseline or missing platform bucket treated as success.
6. `continue-on-error: true`, a trailing `|| true`, or a non-gating step in a
   script that reports pass/fail but always exits 0.
7. A job that only runs on `workflow_dispatch` or `schedule` while its
   documentation implies per-PR enforcement.

## Phase 4 - Documentation reconciliation

Compare every quantitative claim in `README.md`, `CLAUDE.md`, `AGENTS.md`,
`CONTRIBUTING.md`, and `docs/**` against the configured value. Report each
mismatch with both numbers and both file locations. Documented thresholds that
exceed enforced thresholds are the most damaging kind, because they are the
numbers people quote.

## Phase 5 - Cross-repository drift (optional)

When a sibling repository is named, run phases 1-3 against both and produce a
side-by-side table of: coverage thresholds per language, mutation threshold and
scope, max-LOC cap, complexity limits, OS/version matrix breadth, pre-commit
strictness, and perf/memory budgets. Report each divergence with the stricter
side marked, and state which direction of convergence is worth the cost. Do not
assume the stricter side is always right; note where the looser setting is a
deliberate, documented trade-off.

## Phase 6 - Report

Use `assets/report-template.md`. Every finding carries: severity, the evidence
(file:line and the CI command), the concrete one-line fix, and whether it is a
real hole or an accepted trade-off.

Severity:

| Severity | Meaning |
|----------|---------|
| `critical` | The gate cannot fail, and its subject is security-relevant or is a headline quality claim. |
| `high` | The gate cannot fail, or the documented value materially exceeds the enforced value. |
| `medium` | The gate can fail but has an undocumented escape hatch, a narrow matrix, or an unratcheted waiver. |
| `low` | Cosmetic drift, stale comments, unreachable config. |

Close with a short "what this repository genuinely enforces" summary. Teams
usually over-estimate this list, and the corrected version is the most valuable
paragraph in the report.

## Recommending fixes

Order remediation by *cost to close*, not by severity alone. A `critical`
finding fixed by changing `npm test` to `npm run test:coverage` in one CI step
outranks a `high` finding that needs a new OS matrix.

For anything the team decides to accept rather than fix, propose an **expiring
waiver** rather than prose in a doc: an entry carrying `reason`, `owner`, and
`expires_on`, checked by CI, with expiry failing the build. Permanent prose
waivers are how gate erosion becomes invisible.

## Out of scope

Writing or fixing tests; making failing CI pass; performance tuning; security
review of application code; changing thresholds without approval. This skill
reports; humans decide.

## Supporting files

| File | Purpose |
|------|---------|
| `references/detectors.md` | The vacuous-pass detector catalogue. |
| `scripts/gate_inventory.py` | Mechanical evidence collection. |
| `assets/report-template.md` | Output structure. |
