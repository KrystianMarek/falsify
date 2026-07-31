<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Equivalence judging

Mutant equivalence is undecidable in general. It is nonetheless tractable in
practice, because the mutants that survive a strong suite cluster into a small
number of recognisable classes.

Published measurements of an LLM equivalence judge put it at roughly
precision 0.79 / recall 0.47 when used alone, rising to about 0.95 / 0.96 when a
cheap deterministic pre-filter runs first. Run stage 1 before stage 2, always.

## Stage 1 - deterministic pre-filter

Accept as equivalent only when the property is mechanically provable. For each
candidate, obtain the mutant diff from the engine and check:

| Rule | Test | Verdict |
|------|------|---------|
| Syntactic identity | Normalised mutant source (whitespace, comment, and formatting-insensitive) equals the original | `EQUIV` |
| Type erasure | The mutation is confined to `typing.cast`, a Rust `as`, or a TS `as T` | `EQUIV` |
| Unreachable default | The mutation changes a parameter default and every call site in the repository passes that parameter explicitly | `EQUIV` if the parameter is not security-relevant; otherwise `TEST` |
| Redundant exception member | The mutation removes an exception type from a handler tuple, and the removed type is a subclass of another member | `EQUIV` |
| Dead branch | The mutation is inside a branch proven unreachable by an earlier guard in the same function | `REMOVE`, not `EQUIV` |

Anything not matching a rule falls through to stage 2. Never extend this table
with a judgement call - if a rule needs a "usually", it belongs in stage 2.

## Stage 2 - adversarial judge

The judge's task is **not** "is this equivalent?". Framed that way, an LLM
agrees far too readily. The task is:

> Construct a concrete input, state, configuration, or interleaving under which
> the mutant and the original produce observably different behaviour. Observable
> means: a different return value, a different raised exception, a different
> call made to a collaborator, a different persisted state, or a different
> emitted log or metric that some assertion, alert, or runbook consumes.
>
> If you can construct one, output the witness. If you genuinely cannot,
> state the specific reason no witness exists.

Rules:

1. Run the judge on the **diff plus the enclosing function plus its call
   sites**, not the file. Isolated diffs produce confident nonsense.
2. A witness found means the mutant is `TEST`, and Phase 4 uses that witness as
   the test input. Most of the judge's value comes from this path, not from
   confirming equivalence.
3. "I could not write a test" is never a reason for equivalence. Neither is
   "this is hard to reach", "this is only defensive", or "coverage is already
   100%". The only acceptable reason is a specific argument that no execution
   can distinguish the two programs.
4. When the judge is uncertain, the answer is `UNKNOWN`, not `EQUIV`. Report
   unknowns for human review; do not let them silently become exemptions.

## Output format

For each mutant judged equivalent, emit a proposal in the shape the
repository's ledger requires. Two common shapes:

**External allowlist** (a TOML/JSON file keyed by mutant identity):

```toml
[[equivalent]]
mutant = "<exact id as the engine prints it>"
reason = """
<Why no execution can distinguish mutant from original. Name the specific
mechanism: which call sites override the default, which subclass relation makes
the handler member redundant, which consumer does not read the string. State
what would make this reason false.>
"""
```

**In-source pragma** (a comment on the mutated line):

```python
value = typing.cast(int, raw)  # pragma: no mutate -- type erasure, no runtime effect
```

Include the separator and phrasing the repository already uses. Match the
existing entries exactly; a ledger that a linter cannot parse is worse than no
entry.

## Boundaries

- This skill **proposes**; a human **applies**. Never write to the ledger, never
  insert a pragma, never edit mutation config or thresholds.
- Never propose an exemption for a mutant whose status is `no_tests`,
  `skipped`, `not_checked`, or `timeout`. Those are binding or infrastructure
  defects. An exemption there hides the defect permanently.
- Never propose an exemption on a security-relevant surface: authentication,
  authorisation, token or signature comparison, path handling, deserialisation,
  input validation, permission bits, TLS or certificate handling. If one of
  these truly resists a test, escalate it as a specification gap.
- Report the count of proposed equivalents alongside the score. A run that
  "reaches 100%" by proposing thirty exemptions has not hardened anything, and
  the report must make that obvious.

## Ledger hygiene

- A stale entry (the mutant id no longer exists, typically after renumbering)
  must produce a warning, never a silent pass. Report stale entries you notice;
  do not delete them unilaterally.
- Positional mutant ids drift when the source file changes. When proposing an
  entry keyed by index or line, include the mutant diff in the reason so the
  entry can be re-identified after a refactor.
