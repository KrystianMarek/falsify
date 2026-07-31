---
name: regression-witness
description: Prove a bug-fix test fails on the pre-fix commit and passes on the fix, by real git worktree checkout and execution, and discard every candidate that does not. Use when writing a regression test for a bug fix, when a fix landed without a test, when checking whether a patch is genuinely covered, or when a SWE-bench style fail-to-pass witness is needed. NOT for new-feature tests, raising coverage, mutation survivors, or flaky-test triage.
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
  falsify.filter: fail-to-pass
---
<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Regression Witness

Every bug fix ships with a test proven to fail on the pre-fix tree and pass on
the fixed tree. Proven by checking out both trees and running the test, never by
an agent asserting it.

This skill exists because agent-written tests currently do almost nothing.
Across six strong models on SWE-bench Verified, arXiv:2602.07900 found
test-writing frequency to be the same for resolved and unresolved tasks, with
"value-revealing print statements appear much more often than assertion-based
checks", and a prompt intervention varying test volume across four models
produced no significant change in outcomes. Those tests were observational, not
falsifying. The missing ingredient is not more tests, it is an oracle.
SWE-bench's own `FAIL_TO_PASS` / `PASS_TO_PASS` criterion is that oracle and is
the de facto standard for "did this patch actually fix it"; R2E-Gym
(arXiv:2504.07164, COLM 2025) showed execution-based verification is what moves
the needle where learned verifiers plateau.

## The contract

A test produced by this skill is proposed **only** when every assurance below
holds. These are boolean guarantees, not aspirations. They are enforced by
`scripts/witness.py`, not by judgement.

| # | Assurance | Meaning |
|---|-----------|---------|
| 1 | Buildable | The test collects or compiles in an isolated `git worktree` at the fix ref. |
| 2 | Fails-before | On a worktree at the pre-fix ref carrying **only** this test, the test fails, and fails with the expected error class rather than an import, collection, or missing-symbol error. |
| 3 | Passes-after | The same test, same command, passes on the fixed tree. |
| 4 | Non-flaky | `N` consecutive runs (default 3) agree on both trees, plus one randomised-order or reseeded run. |
| 5 | Attributable | `git bisect run` over the scoped command converges on exactly the fix commit. Opt-in with `--bisect`, because it is slow. |

Assurance 2 carries the whole skill, and its second half carries assurance 2. A
test that "fails" on the old tree because the function did not exist yet is not
a witness, it is an artefact of the checkout. Distinguishing those two is the
single thing this skill is for.

A candidate that passes on the pre-fix tree is **discarded and reported**.
Discarding is a successful outcome. Proposing an unwitnessed test is a failure.

## Phase 0 - Profile the repository

Never assume the toolchain or the history shape. Learn both, then state what you
learned in one short block before writing anything.

1. **Locate the fix.** The commit, branch, or working-tree diff that resolves
   the bug. Record its ref.
2. **Identify the runner** and the exact command that scopes a run to one test.
   See `references/runners.md`. Get this wrong and every later measurement is
   noise: a mis-typed Go `-run` pattern exits 0 having run nothing.
3. **Learn the conventions** from two or three test files next to the target:
   framework, fixture style, naming, assertion library, import layout.
4. **Determine the pre-fix ref.** Run:

   ```bash
   python3 scripts/witness.py plan --fix-ref <fix>
   ```

   It resolves the ref, lists the files the fix touched split into source and
   test, and warns about harness changes, reverts, and oversized commits.

**Refuse to guess the ref.** `plan` exits 2 on a merge commit, a root commit, or
a commit whose message carries squash markers, unless you pass `--base-ref`
explicitly. When it refuses, do not pick a parent because it looks plausible.
Find the ref by reproduction: check out candidates in a scratch worktree, run
the reported reproduction by hand, and name the first ref that reproduces.
`references/failure-modes.md` section 3 covers squash merges, multi-commit
fixes, and revert-and-reapply.

## Phase 1 - Characterise the bug

Write no test code in this phase. Produce three sentences:

| Line | Content |
|------|---------|
| Symptom | What the reporter observed, in the vocabulary of the public interface. |
| Trigger | The smallest input, state, or sequence that produces it. |
| Difference | The observable gap between what happened and what should have happened. |

If the bug cannot be stated as an observable difference at some public surface,
**stop**. Either the behaviour is unspecified, in which case the specification
gap is the finding and it is worth more than a test, or the "fix" is a
refactor, in which case there is nothing to witness. Report which, and hand
back.

## Phase 2 - Write the candidate against the symptom, not the diff

**Read the issue. Do not read the patch.**

This is the highest-value instruction in the skill and the easiest to skip. A
test derived from the patch tests the patch: it asserts that a particular helper
is called, that an internal structure has a particular shape, that a rewritten
expression evaluates as rewritten. It passes after and fails before, so it
clears all five assurances, and it is still worthless. Any different but correct
fix breaks it, and the original bug can recur without it firing. Worse, it
encodes the fix's mistakes as requirements.

A test derived from the symptom tests the bug. It survives refactors of the fix,
it fails again if the bug returns by another route, and it reads as a
specification rather than a changelog.

So: write the candidate from the Phase 1 three-liner, before opening the diff.
Then check it against three questions.

- Would a different but correct fix still satisfy this assertion?
- If this test passed, would the original bug report still be reproducible?
- Does it name any symbol that is not part of the public surface?

"No", "yes", or "yes" respectively means rewrite it.

Two mechanical constraints follow from the experiment's design. The candidate
must live in exactly one new file, because only that file crosses into the
pre-fix worktree. And it must drive a surface that existed **before** the fix,
because a surface the fix created cannot be witnessed, only demonstrated.

## Phase 3 - Verify

Run the filter. Do not self-assess.

```bash
python3 scripts/witness.py verify \
  --fix-ref <fix> \
  --test-file tests/test_window_regression.py \
  --test-cmd "python -m pytest tests/test_window_regression.py::test_tail_returns_n_items -q -p no:cacheprovider" \
  --collect-cmd "python -m pytest tests/test_window_regression.py --collect-only -q" \
  --expect-error 'AssertionError|^E +assert' \
  --repeats 3 --reseed-arg '--randomly-seed=20260731' \
  --bisect
```

Exit 0 means accepted, 1 means rejected, 2 means the inputs made a verdict
impossible. The JSON verdict lands on stdout, progress on stderr.

`--expect-error` is the regex the pre-fix failure output must match. Supply it
whenever you know the exception class, and always for JavaScript and TypeScript
runners, where a failed import and a failed assertion share exit code 1. Without
it the script applies a built-in deny-list of checkout-failure signatures
instead, which is a weaker guarantee.

Pass `--also-copy` for each new support file the candidate genuinely needs, and
no more. Every extra file that crosses into the pre-fix worktree widens the
experiment, and a fixture that also patches the buggy behaviour will hide the
bug.

On rejection, read the verdict's `detail` string, match it against
`references/failure-modes.md`, and regenerate. After **3** attempts, discard the
candidate and report it. Retrying the same shape a fourth time is wasted work;
the failure modes each have a different remedy.

### Forbidden actions

Violating any of these invalidates the result:

- Do not modify source, config, or fixtures to make the witness work. Only the
  new test file may be added.
- Do not copy anything but the candidate test and its declared `--also-copy`
  files into the pre-fix worktree.
- Do not weaken `--expect-error` to a pattern an `ImportError` satisfies, and do
  not drop it once it has failed. That converts the only real gate into a
  formality.
- Do not report a witness from a remembered or projected result. Report only
  what the final `verify` run printed.
- Do not lower `--repeats`, and do not reframe an intermittent pre-fix failure
  as a pass.
- No tautological assertions, no asserting a literal you just constructed, no
  `print`-based verification. Every check is an assertion.
- Do not run `git checkout`, `git stash`, or `git reset` in the user's working
  tree. All checkouts happen in throwaway worktrees.
- Do not leave a worktree behind. `verify` removes and prunes its own; if one
  survives a crash, remove it before reporting.

## Phase 4 - Report

- The verdict per assurance, copied from the final run, with the pre-fix exit
  code and failure excerpt.
- The exact `verify` command a reviewer can rerun, and the resolved `fix_ref`
  and `base_ref` SHAs it used.
- The `--bisect` result when it ran: the first bad commit and whether it equals
  the fix.
- Every candidate discarded, with which assurance rejected it and why. This is
  the most useful part of the report and the part most often omitted.
- Any bug declared unwitnessable, with the reason and the level at which it
  could be witnessed instead.

## Stop conditions

Stop and hand back, with findings, when any of these hold:

- The pre-fix ref cannot be established by reproduction. Guessing it produces a
  confident, wrong witness.
- The fix changed the harness so deeply that the pre-fix tree cannot host the
  test. The bug is not testable at this granularity; name the level where it is.
- The bug is intermittent pre-fix after Phase 2 determinism work. Hand off to
  `flake-triage` and state the observed `k` of `n`.
- Three candidates in a row are rejected by the same assurance for the same
  reason. The obstacle is structural, not a wording problem.
- Witnessing the bug would require asserting behaviour that is not specified
  anywhere. Escalate: the specification gap is the finding.

## Out of scope

Writing tests for new features; raising line or branch coverage; mutation
survivors, which belong to `mutation-harden`; flaky-test investigation, which
belongs to `flake-triage`; fuzzing, performance work, and security review. This
skill converts a bug fix into a proven fail-to-pass witness, and nothing else.

## Supporting files

| File | Read when |
|------|-----------|
| `references/runners.md` | Phase 0 and 3 - per-language scoping, cache defeat, randomisation, and the `--expect-error` regex worth using. |
| `references/failure-modes.md` | Phase 3 - the seven ways this experiment lies, how each is detected, and the remedy. |
| `scripts/witness.py` | Phase 0 (`plan`) and Phase 3 (`verify`). Run it; do not reimplement it. |
