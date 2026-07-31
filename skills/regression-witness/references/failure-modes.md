<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Failure modes

The fail-to-pass experiment is simple, which is exactly why it lies
convincingly. Each entry below gives the symptom, what
`scripts/witness.py` can and cannot detect mechanically, and the prescription.

Read this before regenerating a rejected candidate. Most rejections are one of
these seven, and each has a different remedy. Retrying the same shape three
times is wasted work.

---

## 1. The test fails pre-fix for the wrong reason

**The headline failure mode, and the reason this skill exists.**

**Symptom.** Assurance 2 reports a non-zero exit on the pre-fix tree, so the
candidate looks like a witness, but the run never reached the assertion. The
function the test imports did not exist yet, the module was renamed by the fix,
or the test file will not even collect against the old tree.

**Detection.** Reliable. `witness.py` requires two conditions for
`fails_before`: a non-zero exit **and** a match against `--expect-error`. With
no `--expect-error` it applies a deny-list of checkout signatures
(`ModuleNotFoundError`, `ImportError`, `unresolved import`, `undefined:`,
`cannot find symbol`, `SyntaxError`, `error[E0xxx]`, `ERROR collecting`,
`Test suite failed to run`, `no tests ran`, and friends). A hit fails the check
with the detail "the test witnessed the checkout, not the bug".

**Prescription.** Rewrite the candidate against a surface that existed before
the fix. If the fix renamed `parse_header` to `parse_headers`, drive the
behaviour through the public entry point that both trees expose, not through
the renamed symbol. If the fix genuinely added a new public function, there was
no pre-fix behaviour to witness: this is a feature, not a bug fix, and it is out
of scope. Say so and stop.

**Never** weaken `--expect-error` to a pattern that an `ImportError` satisfies.
That converts the only real gate in the skill into a formality.

---

## 2. The fix also changed the harness, fixtures, or a factory

**Symptom.** The candidate is correct, but on the pre-fix tree it fails with a
missing fixture, a `TypeError` on a factory signature, or a `conftest.py` that
does not define what the test asks for. Assurance 2 fails with a checkout
signature, or with an error class that is not the reported bug.

**Detection.** Partial. `witness.py plan` warns when the fix commit touched
paths matching `conftest.py`, `fixtures/`, `factory`, `helpers/`, or `testutil`.
It cannot know which of those the candidate depends on.

**Prescription.** Pass each new or changed support file with a repeatable
`--also-copy`. Only files that the candidate genuinely needs may cross into the
pre-fix worktree, and every one of them widens the experiment: a fixture that
also patches the buggy behaviour will hide the bug. Copy the minimum, and list
what you copied in the report.

If the harness change is deep enough that the pre-fix tree cannot host the test
at all, the bug is not testable at this granularity. Declare that, name the
smaller unit or the higher integration level where it *is* testable, and stop.
An unwitnessed test with a plausible story is worse than an honest gap.

---

## 3. The pre-fix ref does not contain the bug

**Symptom.** Assurance 2 reports the test passing on the "pre-fix" tree. The
candidate looks wrong; the ref is wrong.

Four common causes:

| Cause | What actually happened |
|-------|------------------------|
| Squash merge | The single commit's first parent is the base branch, which may predate or postdate the bug's introduction. |
| Merge commit | Two parents, two different trees, neither obviously "the pre-fix tree". |
| Multi-commit fix | The fix is three commits; only the last one makes the test pass, and only the first one is the true `base`. |
| Revert and reapply | The bug was fixed, reverted, then fixed again. The parent of the second fix contains a *reintroduced* bug with different provenance. |

**Detection.** Reliable for the mechanical cases, heuristic for the rest.
`witness.py` refuses with exit 2 on a merge commit or a root commit when
`--base-ref` is absent, and on a commit whose message carries squash markers
(a `Squashed commit of the following` header, or a `(#123)` subject with two or
more bullet lines). `plan` warns on a revert message and on commits touching
more than twenty files. It cannot detect a multi-commit fix.

**Prescription.** Determine the ref by reproduction, not by topology. Check out
candidate refs in a scratch worktree, run the reported reproduction by hand, and
name the first ref that reproduces with `--base-ref`. For a multi-commit fix,
set `--base-ref` to the commit before the first of them and `--fix-ref` to the
last; expect `--bisect` to report a `first_bad` inside the range rather than at
`--fix-ref`, which is correct information, not a defect.

---

## 4. The bug is flaky or timing dependent

**Symptom.** Assurance 2 passes and assurance 4 fails: the pre-fix tree exits
`[1, 0, 1]`. The bug reproduces sometimes. A witness that fires two runs in
three is not a regression test, it is a new flake in the suite.

**Detection.** Reliable, as a rejection. `non_flaky` requires **every** repeat to
agree on both trees, so an intermittent pre-fix failure is rejected outright.
The script deliberately offers no k-of-n mode: a threshold that an agent can set
is a threshold an agent will lower.

**Prescription.** Make the bug deterministic before witnessing it. Pin the
clock, inject the scheduler, force the interleaving, replace the real sleep with
a controllable one. A race made deterministic is a normal witness. If it cannot
be made deterministic, hand off to `flake-triage` and report the observed
failure rate over the runs you did, stating `k` of `n` explicitly rather than
rounding it up to "reproduces".

---

## 5. The bug only manifests through accumulated state

**Symptom.** The reported bug is real, but the candidate passes on the pre-fix
tree when run in isolation. The corruption needs a prior test to have polluted a
module-level cache, a singleton, a shared temp directory, a database row, or an
environment variable.

**Detection.** None. This is invisible to the script by construction, because
the whole design runs the candidate scoped and alone. An unexplained
`fails_before` failure on a bug you are confident about should send you here.

**Prescription.** Reproduce the polluting state explicitly inside the test.
Prime the cache, construct the singleton in its bad state, write the stale row.
A witness that depends on test ordering is not attributable and will not survive
`--bisect` or a parallel runner. If the pollution cannot be reproduced in-test,
the finding is a test-isolation defect and belongs to `flake-triage`, with the
underlying bug reported separately.

---

## 6. Environment-dependent bugs

**Symptom.** The bug depends on locale, timezone, filesystem case sensitivity,
path separators, CPU architecture, or an environment variable. The worktree
inherits the agent's environment, which is not the reporter's, so `fails_before`
disagrees with the bug report.

**Detection.** None. The script runs `--test-cmd` with the worktree as the
working directory and the ambient environment unchanged. It has no view of what
the reporter's environment was.

**Prescription.** Move the dependency inside the test so the witness carries its
own environment: set `TZ` and re-resolve it, force the locale, construct paths
with the separator under test rather than the platform's, create the case
colliding filenames explicitly. A test that only fails on the reporter's laptop
is not a regression test. If the dependency cannot be moved inside the test,
witness it in CI on the matching runner and record which runner, in the report.

---

## 7. The candidate asserts the implementation, not the behaviour

**Symptom.** Everything passes, and the witness is still worthless. The test
asserts that a particular helper is called, that an internal dictionary has a
particular shape, or that a log line contains a particular string, because the
candidate was written by reading the diff. Any equivalent fix breaks it, and the
original bug could recur without it firing.

Its milder form is the tautology: the test reconstructs the fixed expression and
asserts that the code equals it. It passes after and fails before, so the script
accepts it, and it tests nothing.

**Detection.** None. This is the one failure mode that survives all five
assurances, which is why the skill puts so much weight on writing the candidate
from the issue rather than the patch.

**Prescription.** Write the candidate before reading the patch. State the
reported symptom in one sentence and assert exactly that sentence, in the
vocabulary of the public interface. Then check the assertion against three
questions: would a different but correct fix still satisfy it; would the
original bug report still be reproducible if it passed; does it mention any
symbol that is not part of the public surface. Any "no" or "yes" respectively
means rewrite it.
