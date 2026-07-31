---
name: differential-bootstrap
description: Build back-to-back harnesses comparing two implementations so the oracle is derived, not invented. Use when a refactor, rewrite, port, optimisation, or API version change leaves two implementations of the same behaviour side by side. NOT for single-implementation fuzzing, property-based unit tests, or performance benchmarking.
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
  falsify.filter: divergence-sensitivity
---
<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Differential Bootstrap

Build back-to-back harnesses comparing two implementations so the oracle is
derived, not invented.

The oracle problem is the hardest problem in testing: given an input, what is
the correct output? Hand-written oracles are expensive, incomplete, and
themselves a source of bugs. A differential harness solves it for free: feed
the same input to both implementations and assert they agree. The reference
implementation becomes the oracle. No expected outputs need to be written.

This skill applies when a second implementation exists. Common cases:

| Situation | Side A | Side B |
|-----------|--------|--------|
| Refactor or rewrite | old | new |
| Optimised path beside reference path | slow, obviously correct | fast, suspect |
| Port to another language | original | port |
| API version migration | v1 | v2 |
| Native beside pure-Python / pure-JS | native binding | pure interpreter |
| Two libraries claiming the same behaviour | library A | library B |
| Polyglot repo, same format in two languages | implementation in Go | implementation in Python |

`fuzz-bootstrap` already notes that differential targets are "the highest value
in polyglot repositories". This skill is that idea promoted to first class:
instead of adding a differential assertion inside a fuzz harness as an
afterthought, the entire skill is organised around finding, pairing, and
validating differential harnesses.

## The contract

A differential harness is proposed only when all five assurances hold. They
are enforced by `scripts/differential.py`, not by judgement.

| # | Assurance | Meaning |
|---|-----------|---------|
| 1 | Buildable, both sides callable | The harness compiles and both implementations can be invoked in one process or one run. |
| 2 | Baseline agreement | Zero divergences across the existing fixture corpus plus N generated inputs. A harness that reports divergences on correct code is a false-alarm generator. |
| 3 | Sensitivity | Inject a mutant into one side; the harness MUST report a divergence. A harness that cannot see an injected difference is worthless. Rejecting one is a successful outcome. |
| 4 | Reproducible | Divergences are minimised and replayable from a committed corpus entry. |
| 5 | Total comparison | The normalisation layer is explicitly declared AND is covered by assurance 3. Normalisation that is too lossy lets mutants slip through. |

Assurance 5 is the subtle one. Normalisation is necessary: two implementations
may produce the same logical result with different representations (float
rounding, key order, timestamp format). But normalisation that is too lossy
makes the harness blind to real bugs. Assurance 3 must be run WITH normalisation
active, so that a normalisation hole is caught as a mutant the harness could
not see. Say this plainly: a differential harness with lossy normalisation
passes assurance 2 trivially and fails assurance 3, and that failure is the
most important signal the skill produces.

## Phase 1 - Find the pair

Read `references/pairing.md` for the full guide. The short version:

1. Identify two entry points that claim the same behaviour.
2. Confirm they are comparable: same input domain, same output semantics.
3. Write adapters if the signatures differ (see `references/pairing.md`).
4. Reject the trap of pairing an implementation against itself through a thin
   wrapper. It passes assurance 2 trivially and fails assurance 3.

The "reference" may be a slow brute-force implementation written for the
purpose. This is a legitimate and underused technique: write the simplest
possible correct version, even if it is O(n^3), and use it as the oracle for
the optimised version. The reference does not need to be production-quality; it
needs to be obviously correct.

## Phase 2 - Generate the harness

```bash
python3 scripts/differential.py pair \
  --side-a "module_a.encode" --side-b "module_b.encode" \
  --language python --out harnesses/diff_encode.py
```

The script selects a template from `assets/harness-templates/` for the detected
language and emits a skeleton. Fill in the adapter logic if the signatures
differ.

Rules that decide whether a differential harness is useful or noise:

- **Feed identical input to both sides.** Derive every parameter from the
  input bytes or the generated value. A harness that hardcodes a mode flag
  for one side but not the other tests only half the pair.
- **Compare the normalised output, not the raw output.** The normalisation
  layer must be explicit and declared. See `references/normalisation.md`.
- **Do not catch exceptions on one side only.** If side A raises and side B
  returns, that is a divergence, not a pass.
- **Bound input size.** A 20-byte input should not cause a gigabyte allocation
  on either side.

## Phase 3 - Seed the corpus

Reuse the corpus-seeding approach from `fuzz-bootstrap/scripts/corpus_seed.py`.
The logic is vendored into this skill's script rather than imported across
skill directories, because an installed skill directory must be self-contained.

```bash
python3 scripts/differential.py agree \
  --harness harnesses/diff_encode.py \
  --source testdata --source tests/fixtures \
  --generated 200 --out /tmp/agreement.json
```

The script collects candidate files, deduplicates by content hash, applies a
size cap, and runs both sides over each entry. Divergences are reported with
the input hash and the differing output. A harness that reports divergences on
correct code fails assurance 2 and is not proposed.

## Phase 4 - Sensitivity

This is the assurance that makes the skill worth having.

```bash
python3 scripts/differential.py sensitivity \
  --harness harnesses/diff_encode.py \
  --probe-spec /tmp/probes.json --out /tmp/sensitivity.json
```

`--probe-spec` is a JSON list of mutant probes. Each probe specifies a `file`
(the side to mutate), a `find` string, a `replace` string, and an optional
`label`. The script injects the mutant, runs the harness, and asserts it
reports a divergence. It always restores the file in a `finally` block.

A mutant the harness cannot see is a **normalisation hole**: the normalisation
layer is too lossy at that point. Report it. The harness is rejected until the
hole is closed.

This must be run WITH normalisation active. A harness that is sensitive only
without normalisation is useless, because the deployed harness always runs with
normalisation.

## Phase 5 - Verify and report

```bash
python3 scripts/differential.py verify \
  --harness harnesses/diff_encode.py \
  --probe-spec /tmp/probes.json \
  --source testdata --generated 200
```

`verify` runs all five assurances and emits a single verdict via
`verdict.emit`. Report:

- the pair and the adapters;
- the normalisation layer, explicitly declared;
- the corpus size and provenance;
- any divergences found (minimised input, both outputs);
- any mutants the harness could not see (normalisation holes);
- the exact command a reviewer can run to reproduce the result.

## Forbidden actions

- Do not pair an implementation against itself through a thin wrapper.
- Do not apply normalisation without declaring it and covering it with
  assurance 3.
- Do not weaken normalisation to make assurance 2 pass; that breaks assurance 3.
- Do not catch exceptions on one side only and call it agreement.
- Do not commit a harness that fails assurance 2 on correct code. Fix the
  harness or fix the code; do not silence the divergence.
- Do not import across skill directories at runtime; an installed skill is
  self-contained.

## Out of scope

Single-implementation fuzzing (use `fuzz-bootstrap`); property-based unit
tests; performance benchmarking; security review of either implementation.
This skill builds and validates differential harnesses; it does not fix bugs
found by them.

## Evidence

| Source | Relevance |
|--------|-----------|
| DUMPLING, *Fine-grained Differential JavaScript Engine Fuzzing*, NDSS 2025 | Differential fuzzing of JS engines; input structure awareness |
| TWINFUZZ, *Differential Testing of Video Hardware Acceleration Stacks*, NDSS 2025 | Differential testing across hardware/software stacks |
| Quarkslab, *differential fuzzing for cryptography* | Differential fuzzing for cryptographic implementations |
| Google OSS-Fuzz-Gen | LLM-generated fuzz targets, already cited by `fuzz-bootstrap` |

## Supporting files

| File | Purpose |
|------|---------|
| `references/pairing.md` | How to find and validate a good pair; adapters; cross-language pairing; the self-pairing trap |
| `references/normalisation.md` | The normalisation catalogue; the sensitivity cost of each; what mutant each over-broad normalisation hides |
| `assets/harness-templates/` | Per-language harness skeletons (Go, Rust, Python, TypeScript) |
| `scripts/differential.py` | The four-subcommand filter: pair, agree, sensitivity, verify |
