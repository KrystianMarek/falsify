<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Per-test mutation attribution

The dynamic oracle for vacuity: for test T, take the mutants on the lines T
covers. If no mutant covered by T is killed by T, then T is empirically vacuous.

Two paths exist. **Native attribution** produces the full matrix in one run.
**Poison fallback** runs the suite once per (test, function) pair. The cost
difference is roughly N to N-squared, so prefer native attribution whenever the
engine supports it.

| Engine | Native attribution | Poison fallback | Cost model |
|--------|-------------------|-----------------|------------|
| PIT (Java) | yes | optional | one run |
| Stryker (TS/JS/.NET) | yes | optional | one run |
| mutmut (Python) | no | required | one run per pair |
| cosmic-ray (Python) | no | required | one run per pair |
| cargo-mutants (Rust) | no | required | one run per pair |
| gremlins (Go) | no | required | one run per pair |
| custom (JSON) | yes, if you supply the matrix | optional | one run |

---

## Native attribution

### PIT (Java)

PIT produces a full mutation matrix when configured with
`exportFullMutationMatrix=true`. Each `<mutation>` element in the XML report
carries `killingTests` and `succeedingTests` comma-separated lists.

**Command.**

```
mvn org.pitest:pitest-maven:test \
  -DwithHistory=true \
  -DexportFullMutationMatrix=true \
  -DoutputFormats=XML
```

**Output.** `target/pit-reports/<timestamp>/mutations.xml`.

**Parsing.** `scripts/vacuity.py attribute --engine pit --results mutations.xml`
reads `killingTests` and `succeedingTests` per mutant and builds a per-test map
of covered and killed mutant identifiers.

**Cost.** One mutation run, same as a standard PIT execution. The matrix is a
side effect of the normal report, so there is no overhead.

### Stryker (TypeScript / JavaScript / .NET)

Stryker's JSON reporter emits a `killedBy` field on each mutant and a
`coveredBy` field listing the test IDs that executed the mutated line.

**Command.**

```
npx stryker run --reporters json
```

**Output.** `reports/mutation/mutation.json` (configurable via
`mutator.outdir`).

**Parsing.** `scripts/vacuity.py attribute --engine stryker --results
mutation.json` resolves test IDs to names from the `testFiles` section and
builds the per-test map.

**Cost.** One run. Stryker already tracks which test executed each mutant; the
JSON reporter just surfaces it.

### Custom JSON

Any engine that can emit a per-test matrix as JSON is supported directly. The
shape is:

```json
{
  "test_add_returns_the_sum": {
    "covered": ["mutant_1", "mutant_3"],
    "killed": ["mutant_1"]
  },
  "test_notify_smoke": {
    "covered": ["mutant_2"],
    "killed": []
  }
}
```

`scripts/vacuity.py attribute --engine custom --results matrix.json` consumes
this directly. Build the matrix with any script that reads the engine's raw
output and cross-references a coverage map with a test-to-line map.

---

## Poison fallback

When the engine cannot attribute mutants to individual tests, inject a fault
into each function the test covers and confirm the test fails. This is
`probe.probe_patch` from the `_falsify` library: it replaces text in a source
file, runs the test command, asserts failure, and always restores the file in a
`finally` block.

**Input.** A JSON spec:

```json
{
  "test": "test_add_returns_the_sum",
  "test_cmd": "pytest -q tests/test_calc.py::test_add_returns_the_sum",
  "injections": [
    {
      "file": "src/calc.py",
      "find": "return left + right",
      "replace": "return left - right",
      "label": "swap + for -"
    }
  ]
}
```

**Command.**

```
vacuity.py --shell attribute --poison --spec spec.json
```

The script runs the test green-first, then applies each injection in turn and
requires the test to fail. A test is `discriminating` if at least one injection
is detected, and `vacuous` if none are.

**Cost.** One run per injection. A function with M mutatable sites and a test
covering F functions costs O(F) runs, each a full test invocation. For a suite
of T tests this is O(T x F) in the worst case. Compare this to native
attribution's single run.

**Choosing injections.** The goal is not exhaustive mutation but
discrimination. One injection per covered function is sufficient to prove the
test observes that function's output. If the test fails on the first injection,
no further injection for that function is needed.

**Bytecode cache hazard.** CPython validates a cached `.pyc` against the source
mtime in whole seconds and the source size. A length-preserving injection
applied within the same second as the previous compile reuses the stale `.pyc`,
and the probe then reports a discriminating test as vacuous. `vacuity.py` sets
`PYTHONPYCACHEPREFIX` to a fresh temp directory before each probe run to defeat
this. If you construct a spec by hand and run the injection outside
`vacuity.py`, clear `__pycache__` or set `PYTHONDONTWRITEBYTECODE=1` yourself.

---

## Interpreting the verdict

| Status | Meaning |
|--------|---------|
| `discriminating` | The test kills at least one mutant it covers. It can fail. |
| `vacuous` | The test covers mutants but kills none of them. It cannot fail for the code it claims to test. |
| `no_coverage` | The test covers no mutants at all. It may be unbound, or the code under test may have no mutable surface. |

A `no_coverage` verdict is not the same as `vacuous`. `no_coverage` usually
means the test is not bound to the mutated module at all, the same binding
defect `mutation-harden` diagnoses as the `INFRA` bucket. Fix the binding before
declaring the test vacuous.

---

## Evidence

Coverage and mutation score measure different things. A test suite can achieve
100% line coverage and still leave surviving mutants, because coverage measures
execution and mutation measures assertion. arXiv:2309.02395 documents this gap
empirically. Papadakis et al. (ICSE 2018,
https://dl.acm.org/doi/10.1145/3180155.3180183) show that mutation score
correlates with real fault detection more strongly than coverage does, which is
why this skill's verdict rests on the dynamic check rather than on coverage
alone.

arXiv:2506.07594 reports on LLMs detecting test smells, but the results are
LLM-judged. This is precisely why this skill's final verdict does not rest on an
LLM's opinion: the static scan flags candidates, the dynamic check confirms or
refutes them, and the deletion guard proves the test is removable. An LLM that
calls a test "vacuous" without running a mutation has produced a guess, not a
verdict.
