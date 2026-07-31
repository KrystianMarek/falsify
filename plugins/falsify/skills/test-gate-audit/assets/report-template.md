<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Gate audit report structure

Reproduce this structure. Keep every claim backed by a file:line and a CI
command; drop any finding that cannot be evidenced.

---

## 1. What this repository genuinely enforces

One table. This is the most valuable section, because the honest list is
usually shorter than the assumed one.

| Subject | Enforced value | Where enforced | Blocks merge |
|---------|----------------|----------------|--------------|
| Python coverage | | job + command | yes / no |
| Other-language coverage | | | |
| Mutation score | | | |
| Lint / format | | | |
| Types | | | |
| Complexity | | | |
| Max LOC | | | |
| Perf budget | | | |
| Memory budget | | | |
| Supply chain | | | |

## 2. Findings

One subsection per finding, ordered by cost to close within each severity.

### F-NN. <one-line title>

- **Severity**: critical / high / medium / low
- **Detector**: D<n> from `detectors.md`
- **Declared**: `<file>:<line>` -> `<value>`
- **Invoked by**: `<workflow>:<job>` -> `<command>`, or `none found`
- **Why it cannot fail**: the specific mechanism
- **Fix**: one line, concrete
- **Cost**: trivial / small / large
- **Accepted trade-off**: yes / no, with the reason if yes

## 3. Documentation reconciliation

| Claim | Source | Actual | Source | Delta |
|-------|--------|--------|--------|-------|
| | `CLAUDE.md:12` | | `ci/x.yml:40` | |

Documented values that exceed enforced values go first; those are the numbers
people quote in reviews and planning.

## 4. Coverage and exemption registers

| Register | Entries | Ratcheted | Expiry | Review required |
|----------|---------|-----------|--------|-----------------|
| max-LOC allowlist | | yes / no | | |
| mutation equivalents | | | | |
| coverage omit / partial_branches | | | | |
| lint suppressions | | | | |

Flag any register that grants an open budget rather than capping the current
value, and any register an automated process can write to unreviewed.

## 5. Matrix breadth

| Gating job | OS | Runtime versions | Platform surface it must cover |
|------------|----|------------------|--------------------------------|

Call out any platform-specific code path with no gating job on that platform.

## 6. Cross-repository drift (when a sibling was audited)

| Gate | Repo A | Repo B | Stricter | Converge? |
|------|--------|--------|----------|-----------|

For each row, state whether convergence is worth its cost. Do not assume the
stricter side wins; some looser settings are deliberate and documented.

## 7. Remediation order

Numbered list, ordered by cost to close, each with the severity it clears and
the single command or edit required.

## 8. Proposed waivers

For anything the team accepts rather than fixes, an entry ready to commit:

```yaml
- subject: <gate>
  reason: <why this is acceptable now>
  owner: <person>
  expires_on: <YYYY-MM-DD>
```

Expiry must fail the build. A waiver with no expiry is how gate erosion becomes
invisible.
