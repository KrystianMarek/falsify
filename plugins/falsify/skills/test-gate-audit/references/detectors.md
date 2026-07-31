<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Vacuous-pass detectors

Each detector states what to look for, how to confirm it, and the usual fix.
Confirm every hit by reading the file; the inventory script is heuristic.

---

## D1. Threshold declared, never invoked

**Look for** a coverage or mutation threshold in a runner config where the CI
step calls the variant that does not activate it.

**Confirm** by listing every CI command that touches the package, then checking
whether any of them enables the feature the threshold guards.

**Canonical example.** `vitest.config.ts` declares
`coverage.thresholds = { lines: 90, branches: 85 }`, but CI runs `npm test`
(`vitest run`) rather than `npm run test:coverage`. Coverage is never measured,
so the threshold can never fail.

**Fix.** Point the CI step at the coverage variant, or delete the threshold so
nobody quotes it.

---

## D2. Config resolved from the wrong directory

**Look for** relative paths in coverage or tool config: `--cov=src/pkg`,
`source = ["src/pkg"]`, `paths = ["src"]`.

**Confirm** by running the documented command from the repository root and from
the package directory and comparing the measured file set. A path-form coverage
target resolves against the working directory, not the config location.

**Canonical example.** A package config declares `--cov=src/provide/thing` with
`fail_under = 100`. Run from the package directory it enforces 100%; run from
the repository root it measures nothing, or measures an unrelated directory that
happens to match.

**Fix.** Use the importable module form (`--cov=provide.thing`) so the target is
working-directory independent, or pin the invocation directory in CI and in the
docs.

---

## D3. Root invocation loads a different config

**Look for** a tool config section present in more than one file in the
ancestry, for example `[tool.pytest.ini_options]` in both the repository root
and each package.

**Confirm** by checking which inifile the tool reports at each invocation path.
Most tools take the first match walking upward from the arguments' common
ancestor, so the root config wins for root invocations and silently drops every
per-package threshold.

**Canonical example.** Documentation says "run `pytest` at the root, 100%
coverage enforced", but the root config contains no coverage settings at all.
The documented command enforces nothing.

**Fix.** Either put the gate in the root config, or correct the documentation to
name the invocation that actually gates, and make CI use that one.

---

## D4. Empty selection passes

**Look for** any gate whose pass condition is "no violations found" without also
asserting that the subject set was non-empty.

**Confirm** by checking the output for a zero count: zero mutants generated,
zero tests collected, zero files matched by a glob, an empty marker selection.

**Canonical examples.** A scoped mutation run on a file with no mutable surface
reports `total: 0` and exits 0. A parity-fixture checker whose language glob
resolves to zero files reports "all fixtures covered". A pytest marker deselect
that removes every test in the suite reports success.

**Fix.** Assert `total > 0` (or `files > 0`) as part of the gate, and fail loudly
when the subject set is empty. An explicit "no mutable surface" allowlist is
acceptable; a silent zero is not.

---

## D5. Missing baseline treated as success

**Look for** perf, memory, size, or coverage-delta gates that compare against a
committed baseline file or a per-platform bucket.

**Confirm** by reading the code path taken when the baseline or bucket is
absent. Exiting 0 with a hint is common and means the gate is inert on any
platform whose bucket was never seeded.

**Fix.** Fail on a missing baseline for platforms declared as supported. Keep
the soft path only for explicitly experimental platforms, and list them.

---

## D6. Tolerance so wide the gate is decorative

**Look for** multipliers and tolerances on numeric budgets.

**Confirm** by computing the effective budget. A `tolerance_multiplier` of 5.0
means a 4x regression passes. A 15% allocation tolerance will not catch a slow
leak.

**Fix.** Tighten to a value that would have caught the last real regression, and
record why that value was chosen.

---

## D7. Explicit escape hatches

**Look for** `continue-on-error: true`, trailing `|| true`, `set +e`,
`--exit-zero`, `--soft-fail`, `if: always()` on a gating step, and non-gating
steps inside an aggregate gate script.

**Confirm** by checking whether the aggregate script records the failure but
still exits 0.

**Fix.** Either make it gating or move it to an explicitly informational job so
it is not counted as a gate. An informational check that lives inside the gate
script will be mistaken for a gate.

---

## D8. Scheduled-only enforcement

**Look for** jobs guarded by `if: github.event_name == 'workflow_dispatch' ||
github.event_name == 'schedule'`.

**Confirm** against the documentation. Perf, memory, fuzz, and full-perimeter
mutation jobs are frequently nightly-only for good reason, but the docs often
imply per-PR enforcement.

**Fix.** No code change needed. Correct the documentation, and state the
detection latency the team is accepting.

---

## D9. Coverage exclusions that hide logic

**Look for** `omit`, `exclude`, `partial_branches`, `--ignore-filename-regex`,
`# pragma: no cover`, `/* istanbul ignore */`, and `[ExcludeFromCodeCoverage]`.

**Confirm** whether each exclusion is a generated file, a platform-gated arm, or
real logic. Pay particular attention to `partial_branches` entries written as
code fragments: these are permanent, invisible, per-pattern waivers, and they
tend to outlive the branch that motivated them.

**Fix.** Track each exclusion in an expiring waiver register with `reason`,
`owner`, and `expires_on`.

---

## D10. Narrow matrix presented as broad support

**Look for** the OS and runtime matrix on the job that carries the real gate.

**Confirm** against the platform surface the code actually has. A repository
shipping process, PTY, filesystem-permission, or path-handling code that gates
only on Linux has no evidence for its other supported platforms.

**Fix.** Add the missing platform to the gating job, or narrow the documented
support claim.

---

## D11. Unratcheted debt registers

**Look for** allowlists and baselines: max-LOC allowlists, mutation-equivalent
ledgers, type-error baselines, lint suppression files.

**Confirm** three properties: entries cap the current value rather than granting
an open budget; adding an entry requires review; stale entries are reported.
A register that permits "this file may exceed the limit" instead of "this file
may not exceed 516 lines" is not a ratchet.

**Fix.** Convert to a ceiling-based ratchet, and warn on stale entries without
weakening the gate.

---

## D12. Deferred strictness with no paydown path

**Look for** type-checkers, linters, or test suites moved to
`stages: [manual]`, `continue-on-error`, or an ignore list, with a comment
promising future cleanup.

**Confirm** whether the debt is measured. If there is no count, no baseline, and
no expiry, the deferral is permanent.

**Fix.** Add a ratcheted baseline so the debt can only shrink, and set an
expiry.

---

## D13. Self-approving exemptions

**Look for** any path by which an automated process, including an agent, can add
to a suppression list, waiver register, or exemption ledger without human
review.

**Confirm** by checking whether the CI job that writes the register is the same
one that reads it, and whether the register is included in required review.

**Fix.** Make exemption registers require explicit human approval. Any actor
that can widen its own exemption list can pass any gate.

---

## D14. Aggregate gate that hides a skipped member

**Look for** aggregate scripts and `make quality-gate`-style targets that run a
list of checks.

**Confirm** what happens when a member check's tool is missing: skipped with a
warning, or a hard failure. A tool absent from the CI image silently removes its
check.

**Fix.** Fail when a declared check cannot run. "Tool not installed" is a gate
failure, not a skip.
