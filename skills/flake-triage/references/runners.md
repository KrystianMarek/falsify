<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Runner flags by language

The exact flags for randomisation, isolation, serialisation, network blocking,
and retry, per language. `flake_probe.py` uses these in the `--runner` argument
to build the discrimination matrix.

---

## Python (pytest)

| Purpose | Flag or plugin | Notes |
|---------|---------------|-------|
| Randomise order | `pytest-randomly` | Seeds `random`, `faker`, and `factory_boy`. Seed printed at session start. Disable with `-p no:randomly`. |
| Randomise order (alt) | `pytest-random-order` | `--random-order-bucket=module --random-order-seed=<seed>`. |
| Repeat a single test | `pytest-rerunfailures` | `--reruns N`. Avoid for flake detection; it hides the flake by retrying. |
| Block network | `pytest-socket` | `--disable-socket --allow-unix-socket`. |
| Parallelism | `pytest-xdist` | `-n auto` or `-n <workers>`. `-p no:xdist` disables. |
| Isolation | `-p no:randomly` | Runs in declaration order, no randomisation. |
| Hash seed | `PYTHONHASHSEED=0` | Pin externally; affects dict and set iteration. |
| Reverse order | `--reverse` (with `pytest-reverse`) or `-p no:randomly` plus manual ordering | Not a standard plugin; use `recorded-order` with a different seed as the proxy. |

**Isolation command.** `pytest -p no:randomly -p no:xdist tests/test_foo.py::test_bar`

**Suite under recorded seed.** `pytest --randomly-seed=<seed> tests/`

**Suite parallel.** `pytest -p no:randomly -n <workers> tests/`

---

## Go

| Purpose | Flag | Notes |
|---------|------|-------|
| Randomise order | `go test -shuffle=on` | Prints the seed; pass `-shuffle=<seed>` to replay. |
| No randomisation | `go test -shuffle=off` or omit | Default is deterministic by package. |
| Single run, no cache | `go test -count=1` | Required; the default caches results. |
| Race detector | `go test -race` | Data races are real bugs, not flakes. |
| Serial | `go test -p 1 -parallel 1` | One package, one test at a time. |
| Parallel | `go test -p <workers>` | Package-level parallelism. |
| Goroutine leak check | `go.uber.org/goleak` | Add `defer goleak.VerifyNone(t)` to detect leaked goroutines. |
| Network blocking | No built-in; use `httptest.Server` or mock | The Go test framework does not block network by default. |

**Isolation command.** `go test -count=1 -run TestFoo ./pkg/`

**Suite under recorded seed.** `go test -count=1 -shuffle=<seed> ./...`

**Suite parallel.** `go test -count=1 -p <workers> ./...`

---

## Rust (cargo nextest)

| Purpose | Flag | Notes |
|---------|------|-------|
| Per-test process isolation | `cargo nextest run` (default) | Each test runs in its own process; this eliminates in-process shared state. |
| Thread count | `--test-threads <N>` | Controls parallelism within a process. |
| Partition | `--partition count:N/M` | Split a large suite across M processes. |
| Retry | `--retries <N>` | Avoid for flake detection; it hides the flake. |
| Standard runner | `cargo test` | No built-in randomisation; tests run in declaration order within a file. |

**Isolation command.** `cargo nextest run -p mycrate --test test_foo`

**Suite serial.** `cargo nextest run --test-threads 1`

**Suite parallel.** `cargo nextest run --test-threads <workers>`

---

## TypeScript / JavaScript (Jest, Vitest)

### Jest

| Purpose | Flag | Notes |
|---------|------|-------|
| Randomise order | `jest --randomize` | Requires `jest-randomize` or similar. Seed via `--seed=<n>`. |
| Serial | `jest --runInBand` | One test at a time, same process. |
| Parallel | `jest --maxWorkers=<N>` | Worker count. |
| Retry | `jest.retryTimes(N)` | In-test; avoid for flake detection. |
| Isolation | `jest --runInBand --testPathPattern test_foo` | Single test, serial. |

### Vitest

| Purpose | Flag | Notes |
|---------|------|-------|
| Randomise order | `--sequence.shuffle` | Seed via `--sequence.seed=<n>`. |
| Serial | `--no-file-parallelism` | One file at a time. |
| Parallel | `--pool=threads --poolOptions.threads.maxThreads=<N>` | Thread pool. |
| Retry | `retry` option in test config | Avoid for flake detection. |
| Isolation | `vitest run --no-file-parallelism path/to/test` | Single test, serial. |

---

## Java (JUnit 5 / Maven Surefire)

| Purpose | Flag | Notes |
|---------|------|-------|
| Randomise order | Surefire `runOrder=random` | Or JUnit 5 `@TestMethodOrder(MethodOrderer.Random.class)`. |
| Seed | JUnit 5 `MethodOrderer.Random` with `@Random(staticSeed)` | Reproducible random order. |
| Retry | Surefire `rerunFailingTestsCount=N` | Avoid for flake detection. |
| NonDex | `edu.berkeley.cs.jqf.fuzz.nonDex` | Princeton's NonDex framework for detecting order-dependence. |
| iDFlakies | external tool | Detects and classifies order-dependent flaky tests in Maven projects. |
| Isolation | `mvn test -Dtest=ClassName#methodName` | Single test method. |
| Serial | `mvn test -DforkCount=1 -DreuseForks=true` | One fork, reused. |

---

## Generic

When the runner is not recognised, `flake_probe.py --runner generic` falls back
to environment-only configurations (timezone, locale, network, clean state,
concurrent-self). Order and parallelism configurations are marked unavailable.
The agent should supply the runner-specific flags manually via the command
arguments.
