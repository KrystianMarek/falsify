<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Ecosystem adapters

Per ecosystem: the diff tool, how to install it, the exact detect command, the
synthetic break for the non-vacuity proof, exit-code semantics, and the known
false-positive and false-negative traps.

Adding an ecosystem to `scripts/compat_probe.py` is a data change to the
`ADAPTERS` table, not a code change.

---

## Rust

| Field | Value |
|-------|-------|
| Tool | `cargo-semver-checks` |
| Install | `cargo install cargo-semver-checks` |
| Detect | `cargo semver-checks --baseline-rev <ref>` |
| Synthetic break | remove a `pub fn`, or change a return type from `impl Trait` to a concrete type |
| Exit 0 | no breaking changes detected |
| Exit non-zero | breaking changes found, or the tool crashed |

**False positives.** SemVer-compatible changes that the tool flags because of
auto-trait leakage: adding `Send` or `Sync` to a return type via a changed
dependency. Suppress with `#[doc(hidden)]` on the affected item, not by
disabling the check.

**False negatives.** The tool checks the public API surface declared by
`pub` items. Private items reachable through trait objects or `Any` are not
checked. A crate that exposes `dyn Any` as a public return type has no
meaningful ABI gate.

Docs: https://github.com/obi1kanobi/cargo-semver-checks

---

## Protobuf

| Field | Value |
|-------|-------|
| Tool | `buf breaking` (primary), `protolock status` (alternative) |
| Install | `buf` from https://buf.build/docs/installation |
| Detect | `buf breaking --against <ref>` |
| Synthetic break | renumber an existing field, or remove a field without adding it to `reserved` |
| Exit 0 | no breaking changes |
| Exit non-zero | breaking changes detected |

**False positives.** Adding a field is non-breaking for proto3 but `buf` can
flag it as breaking under `FILE` compatibility when the field number collides
with a previously used number in the same file. Use `PACKAGE` compatibility for
wire-format stability.

**False negatives.** `buf` checks schema compatibility, not semantic
compatibility. Changing the meaning of a field (same type, same number,
different semantics) is invisible to the tool. Document semantic changes in
the field comment.

Docs: https://buf.build/docs/breaking/

---

## OpenAPI

| Field | Value |
|-------|-------|
| Tool | `oasdiff breaking` |
| Install | download from https://github.com/oasdiff/oasdiff/releases or `go install github.com/oasdiff/oasdiff@latest` |
| Detect | `oasdiff breaking base.yaml head.yaml` |
| Synthetic break | drop a required field from a request body, or narrow a response type |
| Exit 0 | no breaking changes |
| Exit 1 | breaking changes detected |
| Exit 2 | usage error |

oasdiff ships 506 catalogued breaking-change rules. The catalogue is at
https://www.oasdiff.com/docs/breaking-changes.

**False positives.** Adding a new required response field can be flagged as
breaking under strict consumer compatibility, but is safe for clients that
ignore unknown fields. Use `--format json` and filter by severity when the
strictness is too high.

**False negatives.** Changing a default value, changing error code semantics,
or changing pagination ordering is not in the 506-rule catalogue because it
is semantic, not structural. Pair the structural gate with a review checklist
for semantic changes.

Docs: https://www.oasdiff.com/docs/breaking-changes,
https://github.com/oasdiff/oasdiff

---

## Java

| Field | Value |
|-------|-------|
| Tool | `japicmp` (primary), `revapi` (alternative) |
| Install | Maven plugin or standalone CLI from https://siom79.github.io/japicmp/ |
| Detect | `japicmp --old <baseline.jar> --new <head.jar>` |
| Synthetic break | remove a public method, or change a return type from `List` to `Collection` |
| Exit 0 | no breaking changes |
| Exit non-zero | breaking changes detected |

**False positives.** Generic type erasure can cause `japicmp` to flag a method
whose erased signature is unchanged but whose generic parameter changed. Use
`--ignore-missing-classes` when comparing across major refactors.

**False negatives.** Reflection-accessible fields and methods are not checked
unless the tool is configured with `--access-modifier public`. Default is
`public` only; package-private API is unchecked.

Docs: https://siom79.github.io/japicmp/,
https://revapi.org/

---

## Python

| Field | Value |
|-------|-------|
| Tool | `griffe check` |
| Install | `pip install griffe` |
| Detect | `griffe check <package> -a <baseline-ref> -b <head-ref>` |
| Synthetic break | remove a function from `__all__`, or delete a public function |
| Exit 0 | no breaking changes |
| Exit 1 | breaking changes detected |

`griffe` diffs the public API by analysing the AST of two git refs, so it works
without building or importing the package.

**False positives.** Functions added to `__all__` that were already importable
are flagged as new public API, which is correct but noisy during initial
adoption.

**False negatives.** Dynamic attributes set in `__init__` or via `setattr` are
not in the AST and are not checked. Type annotation changes are not breaking by
default but can be with `--strict`.

Docs: https://mkdocstrings.github.io/griffe/

---

## TypeScript

| Field | Value |
|-------|-------|
| Tool | `@microsoft/api-extractor` (primary), `are-the-types-wrong` (supplementary) |
| Install | `npm install -D @microsoft/api-extractor` |
| Detect | `api-extractor run --local` (compares against the committed `.api.md` report) |
| Synthetic break | remove an exported function, or widen a parameter type |
| Exit 0 | no breaking changes |
| Exit non-zero | breaking changes detected |

`api-extractor` requires a committed API report (`.api.md`). The gate fails
when the report drifts; `--local` prevents regenerating it silently.

**False positives.** Adding a new overload is flagged as a change to the API
report even though it is non-breaking. Review the diff in the `.api.md` file.

**False negatives.** Type-level changes that do not affect runtime behaviour
but break consumers' type inference are the main gap. `are-the-types-wrong`
(https://github.com/arethetypeswrong/arethetypeswrong.github.io) catches some
of these, particularly ESM/CJS interop issues.

Docs: https://api-extractor.com/

---

## Go

| Field | Value |
|-------|-------|
| Tool | `golang.org/x/exp/apidiff` |
| Install | `go install golang.org/x/exp/apidiff@latest` |
| Detect | `apidiff -incompatible <baseline-corpus> <head-corpus>` |
| Synthetic break | remove an exported function, or change a parameter type |
| Exit 0 | no incompatible changes |
| Exit non-zero | incompatible changes detected |

`apidiff` requires a corpus (export data) for each version, produced by
`go tool compile -p <pkg>` or the `api` tool.

**False positives.** Adding a method to an interface is flagged as breaking
because existing implementations no longer satisfy it, which is correct but
often intended.

**False negatives.** Unexported types returned through exported interfaces are
not analysed for signature drift.

Docs: https://pkg.go.dev/golang.org/x/exp/apidiff

---

## GraphQL

| Field | Value |
|-------|-------|
| Tool | `graphql-inspector diff` |
| Install | `npm install -g @graphql-inspector/cli` |
| Detect | `graphql-inspector diff <baseline.graphql> <head.graphql>` |
| Synthetic break | remove a field from a type, or make a nullable field non-nullable |
| Exit 0 | no breaking changes |
| Exit non-zero | breaking changes detected |

Making a field non-nullable is breaking because clients that handle `null`
may not handle the non-null case. Removing a field is always breaking. Adding
an enum value is breaking for exhaustive switch consumers.

**False positives.** Adding a field to an input type is flagged as breaking
under strict mode; set `--safe` to allow additive input changes.

**False negatives.** Directive changes and deprecation status changes are not
diffed by default.

Docs: https://graphql-inspector.com/docs/

---

## Database migrations and SQL schema

This is the ecosystem with the weakest tooling. There is no diff tool that
covers the full space of breaking schema changes with the precision of
`oasdiff` or `cargo-semver-checks`.

Partial coverage:

| Approach | What it catches | What it misses |
|----------|----------------|----------------|
| `sqlfluff lint` on migration files | syntax errors, some style violations | semantic breaking changes |
| `squawk` (PostgreSQL) | unsafe migrations: dropping a column, adding a NOT NULL column without a default | type narrowing, index removal, sequence changes |
| `alembic` / `django` migration review | manual review of the generated migration | everything, by definition |
| Schema snapshot diff | structural drift between two snapshots | semantic changes like default value changes |

Do not pretend database schema gating is solved. State what partial coverage
looks like, and pair the structural check with a human review checklist for
the semantic changes the tools cannot see.

---

## Relationship to test-gate-audit

`test-gate-audit` audits whether CI gates can fail. `compat-gate` adds gates
and proves each one can fail before proposing it. The two skills are
complementary: run `test-gate-audit` after wiring a compat gate to confirm the
wiring is real, not decorative.

`test-gate-audit/references/detectors.md` D4 (empty selection passes) and D7
(explicit escape hatches) are the canonical vacuity instances for compat
gates. A compat gate that runs against zero schema files is D4. A compat gate
with `continue-on-error: true` is D7.
