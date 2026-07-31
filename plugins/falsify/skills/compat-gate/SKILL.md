---
name: compat-gate
description: Add and validate breaking-change gates on public interfaces including API, ABI, schema, and wire format. Use when asked to prevent breaking changes in a Rust crate, protobuf schema, OpenAPI spec, Python package, TypeScript library, Go module, or GraphQL schema, or when verifying that an existing breaking-change gate actually fails. NOT for writing application tests, performance budgets, or security review.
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
  falsify.filter: breaking-change-sensitivity
---
<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Compat Gate

Add breaking-change gates on public interfaces and prove each gate can fail
before proposing it.

The governing idea: **a compat gate that cannot fail is worse than no gate**,
because it buys confidence that the API is stable without providing it. This is
the same thesis as `test-gate-audit`, applied to interfaces instead of tests.
That skill audits existing gates; this one adds new ones and proves them.

A gate is a three-part deterministic filter. All three parts are enforced by
`scripts/compat_probe.py`, not by judgement.

| # | Part | Requirement |
|---|------|-------------|
| 1 | Detects a real break | the diff tool exits non-zero on an actual breaking change between the base ref and the head ref |
| 2 | Non-vacuity proof | synthetically introduce a breaking change and assert the gate fails |
| 3 | Actually wired | the gate is a required CI check, verified by parsing CI config, not assumed |

A gate that survives the non-vacuity proof (the synthetic break does not make
it fail) is discarded, not proposed. A gate that is not wired as required is a
finding, not a gate.

## Phase 1 - Identify the interface and ecosystem

Determine what the public interface is: API surface, ABI, schema, wire format,
or database schema. Match it to an ecosystem adapter in
`references/ecosystems.md`. The adapter names the diff tool, the detect
command, the synthetic break, and the known traps.

If the repository exposes multiple interfaces (for example a Rust crate with an
embedded protobuf schema), gate each one independently. A single gate that
checks only the Rust API does not cover the schema.

## Phase 2 - Detect (part 1)

Run `scripts/compat_probe.py detect --ecosystem <name> --baseline <ref>
--head <ref>` to confirm the diff tool is installed and produces output on a
real diff. The script normalises the tool's output to
`{ecosystem, tool, breaking: [...], exit}`.

If the tool is not installed, report it as an environment error (exit 2). Do
not fall back to manual diffing; a manual diff is a review, not a gate.

## Phase 3 - Non-vacuity proof (part 2)

This is the core of the skill. Inject a synthetic breaking change and confirm
the gate fails. A gate that does not fail on a real break is vacuous.

The synthetic break is ecosystem-specific. See `references/ecosystems.md` for
the exact break per ecosystem. The general pattern:

| Ecosystem | Synthetic break |
|-----------|----------------|
| Rust | remove a `pub fn` or narrow a return type |
| Protobuf | renumber a field or remove without `reserved` |
| OpenAPI | drop a required request field |
| Java | remove a public method |
| Python | remove a function from `__all__` |
| TypeScript | remove an exported function |
| Go | remove an exported function |
| GraphQL | remove a field or make nullable non-nullable |

Run the proof:

```
compat_probe.py --ecosystem <name> prove \
  --gate-cmd '<the gate command>' \
  --target-file <schema or source file> \
  --find '<text to replace>' \
  --replace '<breaking replacement>'
```

The script applies the break via `probe.probe_patch`, runs the gate, requires
failure, and always restores the file in a `finally` block. The file is
byte-identical after the proof.

For ecosystems where the break is a command rather than a text patch (for
example, a git-based diff), use `--inject-cmd` and `--revert-cmd` instead.

If the gate does not fail on the synthetic break, discard it. Do not propose a
vacuous gate. Report the failure and the reason: the gate command may be
checking the wrong file, the tool may not be installed, or the check may be
neutered by an escape hatch.

## Phase 4 - Wiring (part 3)

A gate that is not wired as a required CI check is decorative. Verify the
wiring by parsing CI config, not by assuming it.

Run:

```
compat_probe.py wiring --root <repo root> --gate-keyword <tool name>
```

The script scans `.github/workflows/*.yml` and `.gitlab-ci.yml` for the gate
keyword and checks for escape hatches:

| Pattern | Meaning |
|---------|---------|
| `continue-on-error: true` | the step failure does not fail the job |
| `\|\| true` | the command always exits 0 |
| `--exit-code 0` | the tool is told to never fail |
| `--soft-fail` | the tool is told to never fail |
| `if: always()` | the step runs even when previous steps fail |
| `workflow_dispatch` / `schedule` only | the gate runs manually or nightly, not per-PR |

This is a self-contained check inside `compat_probe.py`. It does not import
across skill directories at runtime, because a skill directory must be
self-contained when installed. For a full CI audit (all gates, not just the
compat gate), run the `test-gate-audit` skill or its `gate_inventory.py`
script. See the relationship section below.

CI template fragments for the most common ecosystems are in
`assets/ci-templates/`. Use them as a starting point, and verify the wiring
with `compat_probe.py wiring` after installation.

## Phase 5 - Verify all three together

Run:

```
compat_probe.py --ecosystem <name> verify \
  --baseline <ref> --gate-cmd '<gate command>' \
  --target-file <file> --find '<text>' --replace '<break>' \
  --wiring-root <repo root> --gate-keyword <tool name>
```

This runs detect, prove, and wiring in sequence and emits a single JSON
verdict on stdout. Exit 0 only when all three pass.

## Phase 6 - Report

Report per gate:

| Field | Content |
|-------|---------|
| Ecosystem | Rust / Protobuf / OpenAPI / ... |
| Tool | cargo-semver-checks / buf / oasdiff / ... |
| Detects real breaks | yes / no (with exit code) |
| Non-vacuity proof | passed / failed (with the synthetic break used) |
| Wired as required | yes / no (with escape hatches found) |
| Verdict | ACCEPT / REJECT |

For every REJECT, state which part failed and the concrete fix. For every
ACCEPT, state the exact CI command a reviewer can run to reproduce.

## Out of scope

Writing application tests; performance budgets; security review; choosing
which SemVer policy to adopt. This skill adds and validates gates; humans
decide the policy.

## Relationship to sibling skills

| Skill | Relationship |
|-------|-------------|
| `test-gate-audit` | audits whether CI gates can fail; this skill adds compat gates. Run `test-gate-audit` after wiring a compat gate to confirm the wiring is real. `test-gate-audit/references/detectors.md` D4 (empty selection passes) and D7 (explicit escape hatches) are the canonical vacuity instances for compat gates: a gate that runs against zero schema files is D4; a gate with `continue-on-error` is D7. |
| `oracle-audit` | finds tests that cannot fail; this skill finds gates that cannot fail. Same thesis, different layer. |

Because skill directories must be self-contained when installed, this skill
does not import `test-gate-audit` scripts at runtime. The wiring check in
`compat_probe.py` is a minimal, self-contained version of the same escape-hatch
detection. For a full audit of all CI gates (not just compat), run the
`test-gate-audit` skill separately.

## Evidence

| Source | Relevance |
|--------|-----------|
| oasdiff 506-rule catalogue | the depth of structural breaking-change detection available for OpenAPI. https://www.oasdiff.com/docs/breaking-changes |
| Pact ecosystem update, May 2025 | consumer-driven contract testing as a complementary approach. https://docs.pact.io/blog/2025/05/28/pact-open-source-update-may-2025 |
| `test-gate-audit` D4, D7 | the vacuity instances this skill proves against. |

## Supporting files

| File | Purpose |
|------|---------|
| `references/ecosystems.md` | Per-ecosystem adapter: tool, install, detect command, synthetic break, traps. |
| `references/breaking-changes.md` | What actually breaks consumers, by change class, with the subtle cases. |
| `scripts/compat_probe.py` | Detect, prove, wiring, and verify. |
| `assets/ci-templates/` | GitHub Actions fragments for Rust, protobuf, OpenAPI, and Python. |
