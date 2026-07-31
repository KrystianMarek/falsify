<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Runner reference

Everything `scripts/witness.py` needs from a language toolchain: how to scope a
run to exactly one test, how to force a fresh run with no result cache, how to
randomise order, and how to tell a collection or compile failure apart from a
genuine assertion failure.

The last column matters more than any other. On the pre-fix tree the exit code
is non-zero either way, so the exit code alone cannot distinguish "the bug
reproduced" from "the checkout could not build". `--expect-error` is what makes
assurance 2 mean something.

| Language | Scope to one test | Fresh run | Randomise | `--expect-error` starter |
|----------|-------------------|-----------|-----------|--------------------------|
| Python | `pytest path::Class::test` | `-p no:cacheprovider` | `--randomly-seed=N` | `AssertionError\|^E +assert` |
| TS/JS (vitest) | `vitest run path -t '<name>'` | `--no-cache` | `--sequence.shuffle --sequence.seed=N` | `AssertionError: expected` |
| TS/JS (jest) | `jest path -t '<name>'` | `--no-cache --ci` | `--randomize --seed=N` | `expect\(received\)` |
| Go | `go test -run '^TestX$' ./pkg` | `-count=1` | `-shuffle=on` | `--- FAIL: TestX` |
| Rust | `cargo test --lib -- path::test --exact` | always fresh | `--test-threads=1` (no shuffle) | `panicked at\|assertion .*failed` |
| Java (maven) | `mvn -Dtest=Class#method test` | `clean test` | `-DrunOrder=random` | `<<< FAILURE!\|AssertionError` |
| Java (gradle) | `gradlew test --tests 'C.m'` | `--rerun-tasks` | JUnit `MethodOrderer$Random` | `<<< FAILURE!\|AssertionError` |

---

## Python (pytest)

```bash
python -m pytest tests/test_window.py::TestTail::test_returns_n_items \
    -q -p no:cacheprovider
python -m pytest tests/test_window.py --collect-only -q     # --collect-cmd
```

Node ids are `path::Class::test` or `path::test`. Parametrised cases append
`[param-id]`, and the id is brittle: it changes whenever the parameter list
changes. Prefer scoping to the function and letting all its parameter cases run.

`-p no:cacheprovider` stops pytest writing `.pytest_cache` into the worktree.
pytest has no result cache that would skip a test, so nothing else is needed for
freshness. `--lf` and `--ff` do read that cache, so never put them in a
`--test-cmd`.

Order randomisation comes from a plugin. With `pytest-randomly`, pass
`--reseed-arg '--randomly-seed=20260731'`, and note that `-p no:randomly` is the
correct way to pin order when you need the *opposite*. With
`pytest-random-order`, use `--random-order --random-order-seed=N`.

**Reading the output.** A collection failure prints `ERROR collecting
tests/test_window.py` followed by the underlying `ModuleNotFoundError` or
`ImportError`, ends with `!!! Interrupted: N errors during collection !!!`, and
exits 2 or 4. An assertion failure prints `FAILED tests/... - assert [4, 5] ==
[3, 4, 5]` and exits 1. Exit 5 means no tests were collected at all, which is a
mis-scoped node id, not a result.

Recommended regex: name the exception you expect, not the generic one, for
example `--expect-error 'ValueError: window must be positive'`. Fall back to
`'AssertionError|^E +assert'` only for pure value bugs.

---

## TypeScript and JavaScript

```bash
npx vitest run src/window.test.ts -t 'tail returns n items' --no-cache
npx jest src/window.test.ts -t 'tail returns n items' --runInBand --no-cache --ci
```

`-t` is the pitfall. It is a **substring regular expression** matched against
the full concatenated name (`describe > describe > test`), not an exact name.
Two consequences:

1. A name that is a prefix of another name runs both tests. Anchor it:
   `-t '^tail returns n items$'`, remembering that the anchors apply to the
   concatenated name including the `describe` prefixes.
2. Regex metacharacters in the test title are interpreted. A title containing
   `tail()` or `[3, 4, 5]` will not match itself. Escape them, or rename the
   test so its title is alphanumeric.

`--runInBand` (jest) forces a single process, which removes worker-scheduling
nondeterminism from the before/after comparison. Jest's `--no-cache` disables
the transform cache, not a result cache; it is worth passing because a stale
transform of a source file that changed between the two trees is a real source
of wrong verdicts.

Randomisation: jest 29.6+ has `--randomize --seed=N`; vitest has
`--sequence.shuffle --sequence.seed=N`.

**Reading the output.** Both runners exit 1 for an assertion failure *and* for a
module that would not load, so the exit code carries no information. Jest prints
`● Test suite failed to run` followed by `Cannot find module '../window'`.
Vitest prints `Error: Failed to load url ./window` or `Failed to resolve import`.
An assertion failure prints `expect(received).toEqual(expected)` (jest) or
`AssertionError: expected [ 4, 5 ] to deeply equal [ 3, 4, 5 ]` (vitest).
Always pass `--expect-error` here.

---

## Go

```bash
go test -run '^TestTailReturnsNItems$' -count=1 ./internal/window
go test -run '^TestTail$/^returns_n_items$' -count=1 ./internal/window   # subtest
go vet ./internal/window                                                 # --collect-cmd
```

`-count=1` is mandatory. Without it Go serves a cached `ok` for an unchanged
package, and the before/after comparison silently reads two cache entries
instead of two runs.

Select the package, not `./...`. A whole-module run makes the scoped assurances
meaningless and makes bisect slow.

Randomise with `-shuffle=on`, or `-shuffle=<seed>` to reproduce an order.

**Reading the output.** A compile failure prints a `# module/pkg [module/pkg.test]`
header then `./window_test.go:9:12: undefined: Tail`, or
`no required module provides package`. A real failure prints `--- FAIL:
TestTailReturnsNItems` with the `t.Errorf` text and `FAIL module/pkg 0.003s`.

**The Go-specific trap.** A `-run` pattern that matches nothing prints
`testing: warning: no tests to run` and `ok module/pkg 0.001s`, and **exits 0**.
That is a silent pass on both trees. `witness.py` treats
`testing: warning: no tests to run` as a checkout signature for exactly this
reason, but confirm the scoping yourself by running with `-v` once and looking
for the `--- PASS:` line before you trust any verdict.

---

## Rust

```bash
cargo test --lib -- window::tests::tail_returns_n_items --exact --nocapture
cargo test --test integration -- tail_returns_n_items --exact
cargo nextest run -E 'test(=window::tests::tail_returns_n_items)'
cargo check --tests                                          # --collect-cmd
```

The `--` separates cargo's arguments from the harness's. `--exact` turns the
default substring filter into an exact match on the full test path. With
nextest, the `=` inside `test(=...)` is the exact-match operator; without it the
filter is a substring match and will pull in neighbours.

Cargo has no test result cache, so every run is fresh. It does have a build
cache, which is what makes the second and third repeats cheap.

There is no order randomisation in libtest. Use `--test-threads=1` when the
before/after results disagree between repeats, to rule out cross-test
interference. `cargo nextest` runs each test in its own process, which is the
strongest isolation available and the better default for this skill.

**Reading the output.** A compile failure prints `error[E0425]: cannot find
function \`tail\` in this scope` or `error[E0432]: unresolved import`, followed
by `error: could not compile`. A real failure prints `thread '...' panicked at
src/window.rs:12:5:` with `assertion \`left == right\` failed`. Both paths exit
101, so match on `error\[E\d{4}\]` to detect the former and
`--expect-error 'panicked at|assertion .*failed'` to require the latter.

---

## Java and Kotlin

```bash
mvn -q -Dtest=WindowTest#tailReturnsNItems -DfailIfNoTests=false test
mvn -q -Dtest=WindowTest -DfailIfNoTests=false test-compile      # --collect-cmd
./gradlew test --tests 'com.example.WindowTest.tailReturnsNItems' --rerun-tasks
```

**The Gradle trap.** Gradle's up-to-date check will skip the `test` task
entirely on a second invocation and report `BUILD SUCCESSFUL` without running
anything. On the pre-fix tree that produces a false pass and discards a real
witness. Always pass `--rerun-tasks`, or `test --rerun` on Gradle 7.6+, or
prefix with `cleanTest`.

For Maven, keep `-DfailIfNoTests=false` out of the command when you want a
mis-typed selector to be loud; add it only when the module legitimately contains
no matching test. Newer Surefire also honours `-DfailIfNoSpecifiedTests=false`.

Randomise with Surefire's `-DrunOrder=random`, or with JUnit 5's
`-Djunit.jupiter.testmethod.order.default=org.junit.jupiter.api.MethodOrderer$Random`.

**Reading the output.** A compile failure prints `[ERROR] COMPILATION ERROR`
and `cannot find symbol`, then `BUILD FAILURE`. A test failure prints
`Tests run: 1, Failures: 1`, `<<< FAILURE!`, and the
`org.opentest4j.AssertionFailedError` or `java.lang.AssertionError` stack. Both
exit 1.

---

## Cross-runner rules

- The `--test-cmd` runs with the worktree root as its working directory. Any
  path in it must be relative to the repository root, and any interpreter or
  toolchain path must be absolute, because the worktree has no virtual
  environment, no `node_modules`, and no build outputs of its own.
- An installed copy of the package under test will shadow the worktree source.
  In Python this is the most common cause of a witness that passes on both
  trees. Force the worktree onto the path (`--shell` plus
  `PYTHONPATH=. python -m pytest ...`), or use an editable install pointed at
  the worktree, and confirm with a one-off `python -c 'import pkg; print(pkg.__file__)'`.
- A `--collect-cmd` that compiles is worth more than one that only parses.
  `cargo check --tests`, `mvn test-compile`, and `tsc --noEmit` all catch a
  broken candidate before four test runs are spent on it.
- Never put a coverage flag, a `-x`/`--exitfirst` flag, or a
  `--last-failed` flag in `--test-cmd`. Each of them makes the exit code depend
  on something other than this one test.
