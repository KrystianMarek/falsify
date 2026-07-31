---
name: property-harden
description: Write property-based tests and metamorphic relations whose discriminating power is proven by injected mutants before the property is proposed. Use when a function's mutants come back no_tests, when the same class of mutant recurs across many lines of one function, or when you need Hypothesis, fast-check, proptest, rapid, or jqwik properties with proven non-vacuity. NOT for coverage-guided fuzzing, kill-tests for individual surviving line mutants, E2E, or UI QA.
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
  falsify.filter: property-discrimination
---
<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Property Harden

Write property-based tests whose discriminating power is proven by injected
mutants before the property is proposed.

This skill exists because the hard problem in property-based testing is not
writing generators, it is thinking of properties. Goldstein et al. (*Property-
Based Testing in Practice*, ICSE 2024 Distinguished Paper) found that "thinking
of properties" is the chief pain point practitioners report. That is exactly
where an LLM helps. Its failure mode is properties that are vacuous or unsound,
which is exactly what a deterministic filter catches.

The filter operationalises the rubric of Vikram et al. (*Can Large Language
Models Write Good Property-Based Tests?*, arXiv:2307.04346): validity,
soundness, and property coverage, where property coverage is measured by
generating property mutants and checking whether the property catches them.
Their automated soundness metric matched human judgement at 100% precision and
97% recall. But the best model produced correct PBTs for only **21%** of
properties extractable from API documentation. That 21% sets the posture: most
candidates will be discarded, and discarding is the system working.

## The contract

A property produced by this skill is proposed **only** when all five checks
below pass. These are boolean guarantees enforced by
`scripts/property_assurance.py`, not by judgement.

| # | Assurance | Meaning |
|---|-----------|---------|
| 1 | Valid | The property collects/compiles and passes N examples against unmutated source. |
| 2 | Non-vacuous | The generator's rejection rate is below `--max-rejection-rate` AND at least `--min-distinct` distinct inputs reached the assertion. Measured from the framework's own statistics. Fails loudly when statistics cannot be parsed. |
| 3 | Sound | A large seeded run (`--sound-examples`, default 2000) passes, repeatedly, against the current implementation. The property does not flag correct code as buggy. |
| 4 | Discriminating | Every supplied mutant makes the property FAIL. Injected via `probe_patch`, the same primitive `mutation-harden` uses. A property that passes on a mutant is rejected. No mutants supplied means rejected, never passed by default. |
| 5 | Replayable | The induced failure was recorded as a regression seed or reproduction argument, and re-running from the recording reproduces the same failure. |

Assurance 4 is the discriminator and is architecturally significant: it reuses
`mutation-harden`'s engine layer (`probe_patch`) as the verifier for a
different artifact type. Where `mutation-harden` targets one surviving line
mutant with one kill-test, `property-harden` targets whole-function invariants
and closes an entire class of mutants with one property.

A candidate that fails any check after at most **3** regeneration attempts is
**discarded and reported**. Discarding is a successful outcome. Silently
keeping an unverified property is a failure.

## Boundaries

| Versus | Direction |
|--------|-----------|
| `mutation-harden` | That skill targets individual surviving LINE mutants with one targeted kill-test. `property-harden` targets whole-function INVARIANTS and functions whose mutants come back `no_tests`. Use `property-harden` when the same class of mutant recurs across many lines of one function, because one property closes them all where twenty kill-tests would be bloat. |
| `fuzz-bootstrap` | Property-based testing explores a space you described; coverage-guided fuzzing explores the space the code actually has, driven by instrumentation feedback. `fuzz-bootstrap/SKILL.md` already says this. Do not contradict it. Note the genuine blur: Go's `testing.F` is both, and Schemathesis is property-based fuzzing. |
| `differential-bootstrap` | When a second implementation exists, the differential oracle is strictly stronger than any invented property. Defer to it. |

## Phase 0 - Profile the repository

Never assume the framework. Learn it, then state what you learned.

Read, in this order, whichever exist:

1. Property test files: search for `@given`, `@property`, `proptest!`, `fc.assert`,
   `fc.property`, `rapid.Check`, `@Property`, `@ForAll`, `@Arbitrary`.
2. Framework config: `pyproject.toml` `[tool.hypothesis]`, `Cargo.toml`
   `[dev-dependencies]` proptest, `package.json` devDependencies fast-check,
   `pom.xml`/`build.gradle` jqwik, `go.mod` rapid.
3. Where the regression corpus lives: `.hypothesis/`, `proptest-regressions/`,
   `testdata/rapid/`, `.jqwik-database/`.
4. The mutation engine available for assurance 4: mutmut, cargo-mutants, Stryker,
   gremlins, PIT. The `probe_patch` primitive works with any source file
   regardless of engine; it does text replacement, not engine-aware mutation.
5. Example-count budget and CI time budget. Properties are slower than unit
   tests; 200 examples at 50 ms each is 10 seconds per property.

Record and report: framework, existing property style, regression corpus
location, mutation engine, example-count budget, CI time budget.

## Phase 1 - Select targets

Prioritise:

- Functions whose mutants come back `no_tests` from the mutation engine. These
  are the functions where `mutation-harden` cannot help (the binding is not the
  issue; the tests are too weak) and a property is the right tool.
- Pure functions: codecs, parsers, normalisers, comparators, serialisers.
- Data structures with invariants: stacks, queues, maps, sets, rings.
- Functions where the same operator-class mutant recurs across many lines.

Deprioritise IO-bound and effectful code. Properties on effectful code require
stateful testing (see `references/stateful.md`), which is higher effort.

## Phase 2 - Choose relations, then stop

Read `references/relations.md`. Select one relation per target function. One
property per relation. Emit the relation list as a table, then **stop and ask
the user to approve the plan** before writing any code.

| Target | Relation | Mutant class it closes |
|--------|----------|----------------------|
| `encode`/`decode` | round-trip | arithmetic swap, off-by-one, literal substitution |
| `normalise` | idempotence | conditional negation, truthiness substitution |
| `merge`/`combine` | commutativity or associativity | argument swap, operator swap |
| `lookup` | identity / absorbing element | boundary flip, default mutation |
| `sort`/`rank` | permutation invariance | comparison flip, iteration mutation |
| `parse` | oracle vs slow reference | all classes |

This stop is a human decision: the relation determines the property, and the
property determines what bugs are found. Prioritisation is not automatable.

## Phase 3 - Write the property and the generator

1. Read `references/generators.md` for the framework-specific generator idioms.
2. Write the generator. Construct valid inputs by transformation, not by
   rejection. `assume()` and `filter()` are the dominant cause of vacuous
   properties. If 80% of generated inputs are rejected, the property tests 20%
   of the space and the non-vacuity check will fail.
3. Write the property in the repository's existing conventions.
4. If the framework has a ghostwriter or scaffold (Hypothesis `ghostwriter`,
   fast-check `fc.record`), use it as a starting point, not a finished product.

## Phase 4 - Run the filter

Run `scripts/property_assurance.py verify`. Do not self-assess.

```bash
python3 scripts/property_assurance.py verify \
  --framework hypothesis \
  --property-cmd "python -m pytest tests/test_codec_property.py --hypothesis-show-statistics" \
  --target-file src/codec.py \
  --mutants '+=>-' \
  --examples 200 \
  --sound-examples 2000
```

On failure, read the verdict JSON, regenerate, retry. After 3 attempts, discard
the candidate and record the reason.

## Phase 5 - Anti-bloat

1. If two properties discriminate the same mutant set, keep the stronger one.
2. A property that discriminates no mutant that an existing test does not
   already kill is not load-bearing. Drop it.
3. Default budget: one property per function. Exceeding it requires a stated
   reason.

## Phase 6 - Report

Report, per property:

- Verdict: accepted or discarded (with reason).
- Rejection rate and distinct-input count (the non-vacuity evidence).
- Mutants discriminated and mutants missed (the surviving gaps, reported even
  when the overall verdict is accepted).
- Seed replay evidence: the recorded seed or regression file, and the
  reproduction command.
- CI time added.

## Forbidden actions

- Do not weaken a property to make it pass. A counterexample is a finding.
- Do not raise `--max-rejection-rate` to get past assurance 2.
- Do not add `assume`/`filter` to dodge a genuine counterexample.
- Do not modify source code. Only test files may change.
- Do not delete a recorded regression seed.
- Do not commit a property whose example count was lowered to fit CI without
  saying so.
- No tautological properties (`f(x) == f(x)`).
- Do not assert on the framework's internals.
- No `print`-based verification. Every check is an assertion.

## Stop conditions

Stop and hand back, with findings, when any of these hold:

- The property keeps finding counterexamples that are genuine bugs. Stop and
  report the bugs. That is the result.
- No relation can be stated without inventing a specification. The
  specification gap is the finding.
- The function is too effectful for PBT. Report it as a stateful-testing
  candidate or out of scope.

## Out of scope

Coverage-guided fuzzing (see `fuzz-bootstrap`); kill-tests for individual
surviving line mutants (see `mutation-harden`); differential testing when a
second implementation exists (see `differential-bootstrap`); E2E, UI, or
browser QA; performance and load testing. A validated property can often be
lifted into a Kani or CBMC model-checking harness; PropProof (ASE 2023) shows
this path. That upgrade is out of scope here but worth flagging in the report.

## Supporting files

| File | Read when |
|------|-----------|
| `references/generators.md` | Phase 3 - per-framework generator idioms, constraint-without-filter techniques, statistics parsing, seed and replay commands. |
| `references/relations.md` | Phase 2 - the relation catalogue: shape, applicability, code example, mutant class discriminated. |
| `references/stateful.md` | Phase 1 - when a target is effectful and stateful PBT earns its cost. |
| `scripts/property_assurance.py` | Phase 4 - the five-check filter. Run it; do not reimplement it. |
