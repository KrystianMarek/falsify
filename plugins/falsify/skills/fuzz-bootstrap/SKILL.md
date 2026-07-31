---
name: fuzz-bootstrap
description: Add coverage-guided fuzz harnesses to code that parses untrusted input, seed their corpora from existing test vectors, and wire a nightly CI job. Use when a repository parses bytes from the network, disk, or users and has no fuzz targets, or when asked to add fuzzing to a parser, decoder, or protocol implementation. NOT for property-based unit tests or load testing.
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
  falsify.filter: coverage-growth
---
<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Fuzz Bootstrap

Stand up coverage-guided fuzzing for the parts of a codebase that consume
untrusted bytes.

Hypothesis, proptest, and fast-check are **not** substitutes. Property-based
testing explores a space you described; coverage-guided fuzzing explores the
space the code actually has, driven by instrumentation feedback. A mature
100%-coverage suite regularly ships parsers that a fuzzer breaks in seconds.

## Phase 1 - Find the attack surface

Rank candidate entry points. A good fuzz target takes a byte string, is
deterministic, is fast, and has no required external state.

Look for functions that:

- decode a wire format: escape sequences, framing, length-prefixed records,
  binary protocols, compression, images;
- parse text into structure: headers, tokens, config, query strings, URLs;
- verify or decode credentials: JWT, signatures, MACs, key files;
- deserialise: JSON, YAML, TOML, protobuf, pickle, custom binary;
- normalise or sanitise: path handling, unicode, HTML/ANSI stripping, filters.

Rank by: reachability from an untrusted source, memory-unsafety exposure, past
CVEs or bugs in the same area, and cyclomatic complexity. Report the ranked list
before writing anything, and let the user pick the first two or three. Never
bulk-generate a harness for every match; unfocused harnesses become permanently
red CI jobs that everyone learns to ignore.

## Phase 2 - Write the harness

One target per entry point. Read `references/harness-patterns.md` for the language idiom.

Rules that decide whether a harness is useful or noise:

- **Consume the whole input.** Derive every parameter from the fuzz bytes, not
  from constants. A harness that hardcodes a mode flag fuzzes half the parser.
- **Catch only expected errors.** Recovering from the parser's own declared
  error type is correct; a blanket catch-all turns every crash into a pass and
  makes the target permanently green and worthless.
- **No I/O, no network, no clock, no randomness.** Non-determinism makes a crash
  irreproducible, and an irreproducible crash cannot be fixed.
- **Bound allocation.** Reject inputs above a size cap before the parser sees
  them, so a 20-byte input cannot request a gigabyte. Otherwise every run ends
  in an out-of-memory that masks real findings.
- **Assert invariants, not just absence of crashes.** Round-trip
  (`decode(encode(x)) == x`), idempotence, and agreement with a slower reference
  implementation all turn a crash-finder into a correctness-finder.
- **Differential targets are the highest value in polyglot repositories.** If
  the same format is implemented in more than one language, fuzz the pair and
  assert byte-identical output. That is a strictly stronger oracle than "did not
  crash", and it directly tests the parity the repository already claims.

## Phase 3 - Seed the corpus

Never start a fuzzer from an empty corpus. Existing golden files, conformance
vectors, and protocol fixtures are already valid inputs that reach deep code
paths, and they save hours of blind exploration.

```bash
python3 scripts/corpus_seed.py \
  --source testdata --source conformance --source tests/fixtures \
  --out fuzz/corpus/<target> --max-bytes 65536
```

The script collects candidate files, deduplicates by content hash, and applies a
size cap. Review what it collected: a corpus of nothing but 40 KB JSON blobs
will mutate slowly. Prefer many small, structurally diverse seeds.

## Phase 4 - Validate the harness before committing it

A harness is only committed when all five checks pass. This mirrors the
assurance contract used by `mutation-harden`, for the same reason: an unverified
artifact that looks like a gate is worse than no gate.

| # | Check | How |
|---|-------|-----|
| 1 | Builds | The fuzz build succeeds with instrumentation enabled. |
| 2 | Runs | A short run completes without the harness itself erroring. |
| 3 | Reaches real code | Coverage over the seed corpus is non-trivial and grows during a short run. A flat coverage curve means the harness is not wired to the parser. |
| 4 | Reproducible | Any crash found reproduces from its saved artifact on a second run. |
| 5 | Bounded | Peak memory and per-input time stay under a stated cap for a 60-second run. |

If a first run finds a crash, that is a result, not a blocker. Minimise it,
reproduce it, and report it as a bug with the artifact attached. Do **not**
weaken the harness to make CI green, and do **not** commit a harness whose only
purpose is to pass check 2 by catching everything.

## Phase 5 - Wire CI

Use `assets/ci-templates/` as the starting point. The shape that works:

- **Pull requests**: short runs (1-2 minutes per target) over the committed
  corpus. This is a regression check, not a bug hunt.
- **Nightly or weekly**: long runs (15+ minutes per target) with the corpus
  persisted as a cache or artifact, so exploration accumulates instead of
  restarting from the seeds every night.
- **Always**: run every crash artifact ever committed as a plain regression
  test, on every PR, forever. This is the highest-value part of the whole
  setup and the part most often skipped.
- Set an explicit job timeout. An unbounded fuzz job will eventually hang a
  runner.

Corpus growth is a maintenance cost. Minimise the corpus periodically
(`go test -fuzz` handles this natively; libFuzzer has `-merge=1`).

## Phase 6 - Report

- Targets added, and the entry point each covers.
- Seed corpus size and provenance.
- Validation evidence for all five checks per target.
- Crashes found: minimised input, stack, and severity assessment.
- The CI jobs added and their schedules.
- The surface still unfuzzed and why, so the gap stays visible.

## Out of scope

Property-based unit tests; load, soak, and stress testing; penetration testing
of a deployed service; fuzzing third-party dependencies. This skill adds fuzz
targets for first-party parsing code.

## Supporting files

| File | Purpose |
|------|---------|
| `references/harness-patterns.md` | Per-language harness idioms and pitfalls. |
| `scripts/corpus_seed.py` | Corpus collection, dedup, and size capping. |
| `assets/ci-templates/` | Workflow fragments for scheduled and PR fuzz jobs. |
