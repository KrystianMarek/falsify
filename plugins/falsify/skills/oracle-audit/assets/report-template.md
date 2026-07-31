<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Oracle audit report structure

Reproduce this structure. Every finding carries the evidence that confirms it
and the verdict that follows from it. Drop any finding the dynamic check did
not confirm.

---

## 1. Summary

| Metric | Count |
|--------|-------|
| Tests scanned | |
| Static findings | |
| Confirmed vacuous (dynamic) | |
| Proposed DELETE | |
| Proposed REPAIR | |
| Kept (guard rejected deletion) | |
| Discriminating tests (control) | |

---

## 2. Findings

One subsection per finding. Order by severity, then by cost to close.

### F-NN. <test name>: <detector title>

- **Severity**: critical / high / medium / low
- **Detector**: V<n> from `references/smells.md`
- **File**: `<path>:<line>`
- **Evidence**: the source fragment or the static signal that flagged it
- **Dynamic check**: `discriminating` / `vacuous` / `no_coverage` / `not run`
- **Verdict**: DELETE / REPAIR / KEEP
- **Guard result**: suite green=yes/no, coverage delta=+/-N, mutation delta=+/-N
- **Uniquely covered lines**: `<file>:<line>` list, or none
- **Fix**: one line, concrete

A finding with `Dynamic check: not run` is a static candidate only. Do not
propose deletion on static evidence alone.

---

## 3. What this suite genuinely verifies

One short paragraph, analogous to `test-gate-audit`'s "what this repository
genuinely enforces". List the tests that are discriminating and what mutant each
one kills. This is the honest answer to "what does this test suite actually
catch", and it is usually shorter than the team assumes.

---

## 4. Deletion guard log

| Test | Suite green | Line delta | Branch delta | Mutation delta | Verdict |
|------|-------------|------------|--------------|----------------|---------|
| | | | | | DELETE / REPAIR |

For every REPAIR verdict, list the uniquely covered lines that blocked deletion
and the one-line repair that would make the test discriminating.

---

## 5. Remediation order

Numbered, ordered by cost to close. Each entry names the test, the action
(delete / repair / link ticket), and the single command or edit required.

---

## 6. Proposed waivers

For tests the team accepts as vacuous rather than fixing, record:

```yaml
- test: <name>
  file: <path>
  detector: V<n>
  reason: <why this is acceptable now>
  owner: <person>
  expires_on: <YYYY-MM-DD>
```

A vacuous test kept without a waiver is how test-suite rot becomes invisible.
