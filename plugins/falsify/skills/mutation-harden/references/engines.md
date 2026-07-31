<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Engine reference

Per-engine commands, result parsing, and the binding defects that produce
`no_tests` / `not_checked` results. Read the section for the engine detected in
Phase 0.

Status vocabulary is normalised across engines by `scripts/assurance.py`:

| Normalised | Meaning |
|------------|---------|
| `killed` | A test failed on the mutant. Good. |
| `survived` | Every bound test passed on the mutant. Real gap or equivalent. |
| `no_tests` | No test was bound to the mutant. **Binding defect, not a test gap.** |
| `timeout` | The mutant made a bound test hang. Usually an infinite loop; sometimes runner contention. |
| `skipped` | The engine declined to mutate or run. Check config. |
| `not_checked` | The run aborted before reaching the mutant. Infrastructure failure. |

---

## mutmut (Python, v3.x)

**Run scoped**

```bash
uv run mutmut run --paths-to-mutate <path>
# or, when the repo wraps it:
uv run python scripts/run_mutation_gate.py --paths <path> --min-mutation-score 100
```

**Read results**

```bash
uv run mutmut results          # sections by status, mutant ids
uv run mutmut show <mutant_id> # the diff for one mutant
```

Mutant ids look like `package.module.x_function_name__mutmut_12`. The `x_`
prefix and `__mutmut_N` suffix are mutmut's trampoline naming; the number is a
positional index that **shifts when the source file changes**. Never store a
bare index as a durable reference without also storing the diff.

**What mutmut refuses to mutate.** `_skip_node_and_children` skips every
decorated function. In practice this means `@pytest.fixture`,
`@model_validator`, `@field_validator`, `@classmethod`, `@property`,
`@router.get`/`@app.post`, and any framework decorator. Class-body attribute
defaults are also not inside a function and are not mutated. A file that is all
Pydantic models plus decorated validators legitimately produces **zero
mutants** - that is not a failure, and adding it to a perimeter that asserts
`total > 0` will break the gate.

**Binding defects that cause mass `no_tests`:**

1. *Path/module mismatch.* mutmut derives a mutant name from the source path
   with separators replaced by dots, after stripping a leading `src.`. The
   coverage trampoline keys on the imported module's `__module__`. If the
   configured path is `packages/foo/src/pkg/mod.py`, the derived name is
   `packages.foo.src.pkg.mod` which never equals `pkg.mod`, so **every** mutant
   in that file reports `no_tests`. Fix: address the file through a path whose
   dotted form equals the import name, e.g. a workspace-root `src/` symlink
   tree, and configure that path.
2. *Suite not in test selection.* mutmut only binds tests it actually runs. A
   covering suite absent from `pytest_add_cli_args_test_selection` binds
   nothing. Fix the selection list, do not write new tests.
3. *Source or tests not copied.* Everything the run needs must be in
   `also_copy`, including shared `conftest.py` files. Missing autouse fixtures
   cause an early failure that aborts the stats phase.
4. *Stats phase runs with `-x`.* One failing test aborts coverage binding for
   every suite ordered after it, mass-reporting later files as `no_tests`.
   Order fragile full-app suites last.
5. *Child-process reaping.* mutmut's fork loop calls `os.wait()` and keys the
   result by its own child PIDs. A test that spawns real subprocesses leaks
   children into that loop, raising `KeyError` and reporting the whole file
   `not_checked` (score 0). Fix: remove real-subprocess suites from the
   selection and mock `subprocess.Popen` / `os.killpg` / `os.getpgid` in an
   autouse fixture gated on the engine's env marker.
6. *Real network or DNS in a forked child.* Calling the C resolver or real HTTP
   inside a forked mutation worker segfaults. Mock `socket.getaddrinfo`, the
   HTTP client, and `asyncio.sleep` in a dedicated kill-suite.

**Timeouts.** mutmut kills a run past `(estimated_test_time + 1) * 15s`. Under
a forked fan-out on a 2-core CI runner, a locally sub-second test can tip a
borderline mutant into a flaky `timeout`. Raise `--timeout` before treating a
timeout as a real hang.

---

## gremlins (Go)

**Run scoped**

```bash
gremlins unleash --workers=1 --test-cpu=1 --timeout-coefficient=30 \
  --threshold-efficacy=100 ./<package>
```

Run one package per sweep. Gremlins has no cross-package aggregation, and a
single whole-module sweep hides which package regressed.

**Statuses:** `KILLED`, `LIVED`, `NOT_COVERED`, `TIMED_OUT`, `NOT_VIABLE`,
`SKIPPED`. Treat `NOT_VIABLE` (mutant does not compile) and `SKIPPED` as
acceptable; treat `NOT_COVERED` as `no_tests` and `TIMED_OUT` as a failure to
investigate, never as a pass.

**Mutant identity** is `(package, file, line, column, mutator)`. This is stable
across unrelated edits in the same file, which makes a line/column-keyed
exemption ledger workable - but it does drift when lines above it move.

---

## Stryker (TypeScript / JavaScript / C# / Scala)

**Run scoped**

```bash
npx stryker run --mutate "src/<path>/**/*.ts"
```

**Read results** from the JSON report (`reports/mutation/mutation.json`,
mutation-testing-elements schema): `files[path].mutants[]` with `id`, `status`
(`Killed`, `Survived`, `NoCoverage`, `Timeout`, `CompileError`, `Ignored`),
`mutatorName`, and `location`.

Notes: `coverageAnalysis: 'perTest'` cannot trace dynamic `import()`, so modules
built around dynamic imports report artificially low scores - exclude them with
a documented reason rather than writing tests that cannot bind. `ignoreStatic`
suppresses mutants in module-level initialisation.

---

## cargo-mutants (Rust)

**Run scoped**

```bash
cargo mutants --file <path> --test-tool nextest --timeout-multiplier 4
```

**Read results** from `mutants.out/outcomes.json`: `outcomes[]` each with
`scenario.Mutant` (file, line, replacement) and `summary` (`CaughtMutant`,
`MissedMutant`, `Timeout`, `Unviable`).

Rust runs are slow. Scope to a single file, and treat a whole-crate run as a
nightly/advisory job rather than a PR gate.

---

## PIT / pitest (Java, Kotlin)

**Run scoped**

```bash
mvn -Dfeatures="+EXPORT" -DtargetClasses="com.example.pkg.*" \
    -DtargetTests="com.example.pkg.*" org.pitest:pitest-maven:mutationCoverage
```

**Read results** from `target/pit-reports/**/mutations.xml`: each `<mutation>`
carries `detected`, `status`, `mutatedClass`, `mutatedMethod`, `lineNumber`,
`mutator`, and the killing test.

Generate the report **per package**, not per project. Whole-project reports on
large codebases exceed ten minutes and serialise every developer behind one run.

---

## Custom / in-house mutators

Some repositories ship a hand-rolled mutator (for example, a boolean-operator
flipper driven by `ci/mutation_gate.py`). For these:

1. Read the gate script and extract its status vocabulary, its perimeter list,
   its exemption file format, and its exit-code contract.
2. Determine what it treats as an acceptable non-kill. A common and correct
   convention is that a mutant which fails to compile counts as killed.
3. Drive it through `scripts/assurance.py --engine custom --status-cmd ...`,
   where the command emits one JSON object per line with `mutant` and `status`.

---

## Cross-engine rules

- Always compare a **before** and an **after** status map for the same scope.
  A rising score with an unchanged target mutant means the test killed something
  else by accident.
- Never trust a run whose total mutant count changed between baseline and
  verification unless source was intentionally deleted. A changed total means
  the perimeter or the file shifted underneath the comparison.
- A scoped run reporting `total == 0` is only acceptable when the file has no
  mutable surface (see the mutmut decorator note). Otherwise it is a
  misconfiguration, and it must not be reported as a pass.
