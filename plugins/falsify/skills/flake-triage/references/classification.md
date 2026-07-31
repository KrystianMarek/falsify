<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Flaky-test classification

Each class states the signature, the discriminating experiment, the
deterministic replay recipe, the usual root cause, and the correct fix versus
the neutering fix that assurance 4 must reject.

The discrimination matrix in `scripts/flake_probe.py` maps to these classes.
When evidence supports more than one, the classifier reports `ambiguous` with
the candidate set rather than guessing.

---

## order-dependent

The test passes in isolation but fails in the suite under a specific order.
The failure depends on another test running before it.

**Signature.** `isolation` passes; `recorded-order` or `reverse-order` fails
deterministically; the result flips when the order changes.

**Discriminating experiment.** Run the suite under the recorded seed, then
under a different seed. The test fails under one and passes under the other.

**Replay recipe.** Run the suite with the recorded seed, N consecutive times.
All must fail.

**Root cause.** The test reads shared state left by another test, or another
test mutates state this test depends on without restoring it.

### iDFlakies sub-cases

The iDFlakies taxonomy distinguishes four sub-cases that need different fixes.
The classifier names the class; the agent determines the sub-case by inspecting
the test and its neighbours.

| Sub-case | Definition | Correct fix | Neutering fix to reject |
|----------|-----------|-------------|--------------------------|
| **victim** | The test is correct but reads state polluted by another test. | Fix the polluter: add teardown or isolation in the polluting test. | Adding `sleep` or a retry to the victim. |
| **polluter** | The test writes state that breaks a later test. | Add teardown or fixture isolation in this test. | Deleting the state-setting code. |
| **brittle** | The test depends on state existing from a prior test but does not set it up. | Make the test set up its own state; do not rely on ordering. | Adding a `skip` when the state is absent. |
| **state-setter** | The test exists only to set up state for a brittle test. | Convert to a fixture or factory; remove the ordering dependency. | Deleting the state-setter and marking the brittle test `xfail`. |

**Correct fix.** Eliminate the ordering dependency: use a fixture that sets up
and tears down state, isolate the test in its own process or module, or fix the
polluter's teardown.

**Neutering fix.** Adding a retry, deleting the assertion that reads shared
state, or marking the test `xfail` under "certain orders".

---

## nondeterministic-in-isolation

The test fails nondeterministically even when run alone, with no other test
involved and no order dependency. This is the residual class: the discrimination
matrix found no environmental trigger, but the test still flips.

**Signature.** `isolation` is mixed (both pass and fail across runs); no other
configuration deterministically flips the result.

**Discriminating experiment.** Run the test alone, N times, under the pinned
environment. Both outcomes appear. No configuration in the matrix makes the
failure deterministic.

**Replay recipe.** Run the test in isolation N times (default `repeats * 2`).
At least one failure must appear. This is the weakest replay guarantee; the
agent should investigate further to find the hidden trigger, which often turns
out to be one of the classes below that the matrix could not isolate.

**Root cause.** The test reads a source of nondeterminism that the matrix did
not pin: `time.time()`, a random source not seeded by the test framework, a
filesystem race, a PID-dependent path, or a hardware-dependent assumption.

**Correct fix.** Replace the nondeterministic source with an injected
deterministic one: pass a clock, seed the RNG explicitly, use a fixed temp
directory, or mock the environment.

**Neutering fix.** Wrapping the assertion in `try/except` and returning, or
converting the assertion into a warning.

---

## parallelism-dependent

The test passes serially but fails when the suite runs in parallel.

**Signature.** `serial` passes; `parallel` fails deterministically.

**Discriminating experiment.** Run the suite with one worker, then with N
workers. The test fails only under parallelism.

**Replay recipe.** Run the suite with N workers, M consecutive times. All must
fail.

**Root cause.** Shared mutable state across tests running in the same process,
a race on a shared resource (file, port, database row), or a test that assumes
it is the only consumer of a global.

**Correct fix.** Isolate the test in its own process (pytest-xdist
`--boxed`, cargo nextest per-test process isolation), or eliminate the shared
state.

**Neutering fix.** Reducing the worker count to 1 globally, or marking the
test `skip` when `WORKERS > 1`.

---

## time-or-timezone-dependent

The test depends on the current time or the timezone.

**Signature.** `isolation` passes under the pinned timezone but fails under
`alt-tz`, or `isolation` is mixed but `frozen-clock` passes deterministically.

**Discriminating experiment.** Run the test under a different timezone, then
with the clock frozen. The test flips on one of these.

**Replay recipe.** Run the test under the discriminating timezone or with the
frozen clock, M consecutive times. All must fail (or all must pass, depending
on direction).

**Root cause.** The test uses `datetime.now()` or `time.time()` without
injection, assumes a specific timezone, or computes a duration that crosses a
daylight-saving boundary.

**Correct fix.** Inject a fixed clock or timestamp; use timezone-aware
comparisons; parameterise the test over timezones if the behaviour is
timezone-aware.

**Neutering fix.** Widening a time-based tolerance to 24 hours, or wrapping
the time check in `try/except`.

---

## environment-or-locale-dependent

The test depends on environment variables or locale settings.

**Signature.** `isolation` passes but `alt-lang` fails deterministically.

**Discriminating experiment.** Run the test under a different `LANG` and
`LC_ALL`. The test flips.

**Replay recipe.** Run the test under the discriminating locale, M consecutive
times. All must fail.

**Root cause.** The test assumes a specific date format, sorting order, or
error message language. It reads an environment variable without a default, or
relies on a locale-dependent system call.

**Correct fix.** Set the environment explicitly in the test, use locale-
independent APIs, or assert on structured data rather than formatted strings.

**Neutering fix.** Deleting the locale-dependent assertion, or catching the
exception and asserting only on the error type.

---

## resource-or-port-dependent

The test fails when it cannot acquire a resource (port, file lock, database
connection) or when two instances contend.

**Signature.** `isolation` passes but `concurrent-self` fails, or the test
fails intermittently with a "resource busy" or "address in use" error.

**Discriminating experiment.** Run two copies of the test concurrently. The
second copy fails because the resource is held by the first.

**Replay recipe.** Run two copies concurrently, M times. At least one copy
must fail each time.

**Root cause.** The test binds a fixed port, creates a fixed temp file, or
acquires a named lock without cleanup.

**Correct fix.** Use an ephemeral port or a unique temp directory per test
instance; acquire the resource in a fixture with guaranteed teardown.

**Neutering fix.** Catching the "resource busy" error and skipping the test,
or reducing the assertion to "the resource was requested".

---

## network-dependent

The test depends on network availability or a specific external service.

**Signature.** `isolation` passes but `no-network` fails, or the test fails
intermittently with a connection timeout.

**Discriminating experiment.** Run the test with the network blocked (proxy
pointed at a dead address, or `pytest-socket`). The test fails.

**Replay recipe.** Run the test with the network blocked, M consecutive times.
All must fail.

**Root cause.** The test makes a real network call without mocking, or relies
on a DNS resolution that succeeds only when the network is available.

**Correct fix.** Mock the network call, or use a recorded fixture. Remove the
network dependency from the test.

**Neutering fix.** Catching `ConnectionError` and returning, or wrapping the
call in a retry loop.

---

## shared-state-dependent

The test depends on state shared across tests through a module-level global,
a class variable, a singleton, or a shared file, but the dependency is not
order-dependent in the iDFlakies sense. The state accumulates across runs.

**Signature.** `isolation` passes but `clean-state` fails, or the test fails
only after a prior run has left state behind.

**Discriminating experiment.** Run the test with a clean temp directory and
cache. The test passes. Run it again without cleanup. It fails.

**Replay recipe.** Run the test twice in succession without cleanup. The
second run must fail.

**Root cause.** A module-level global is mutated by the test and not restored,
or a cache file persists across runs with stale data.

**Correct fix.** Reset the shared state in a fixture with teardown, or
eliminate the global in favour of per-instance state.

**Neutering fix.** Deleting the assertion that reads the shared state, or
adding a `conftest.py` that clears the global but does not restore the test's
ability to detect stale state.
