<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Finding and validating a pair

How to find two implementations worth comparing, how to make them comparable,
and how to avoid the traps that make a differential harness useless.

---

## What makes two implementations comparable

Two implementations are comparable when:

1. **Same input domain.** Both accept the same set of inputs, or the harness
   can transform a shared input into each side's expected form without losing
   information.
2. **Same output semantics.** Both produce outputs that mean the same thing,
   even if the representation differs (see `references/normalisation.md`).
3. **Comparable determinism.** Either both are deterministic, or the
   non-determinism is injected and controlled (a seeded RNG passed to both
   sides).

A pair that fails condition 1 is not a differential pair; it is two unrelated
tests. A pair that fails condition 2 produces divergences on every input, which
is a false-alarm generator. A pair that fails condition 3 produces divergences
that cannot be reproduced, which makes the harness untrustworthy.

---

## Adapters for differing signatures

Implementations rarely share an exact signature. An adapter bridges the gap
without introducing logic that could mask a divergence.

| Situation | Adapter pattern | Pitfall |
|-----------|----------------|---------|
| Different argument order | Reorder in the adapter | Do not also reorder in the comparison; that hides a swap bug |
| Different default arguments | Supply all arguments explicitly to both sides | A default that differs between sides is itself a divergence |
| One side takes a struct, the other takes positional args | Build the struct from the positional args | Ensure every field is populated; an unset field is a hidden default |
| One side returns a struct, the other returns a tuple | Extract the same logical fields from both | Compare field-by-field, not by serialising both and comparing strings |
| One side raises, the other returns an error code | Normalise both to a common error representation | Compare error identity, not error message text (see `normalisation.md`) |

The adapter must be trivial enough to inspect and verify by reading. If the
adapter contains branching logic, it is doing the implementation's job and will
mask divergences.

---

## When only one side is deterministic

If one side is deterministic and the other is not, the pair is still usable,
but the non-determinism must be controlled:

- **Seed the RNG.** Pass a seed derived from the input to the non-deterministic
  side. Both sides now produce the same output for the same input+seed.
- **Freeze the clock.** If the non-determinism is time-based, inject a fixed
  timestamp.
- **Block external state.** If the non-determinism is environmental (network,
  filesystem), mock or block it.

If the non-determinism cannot be controlled, the pair is not usable. A
differential harness that is non-reproducible cannot distinguish a real bug
from a race, and assurance 4 fails by construction.

---

## The brute-force reference technique

When no second implementation exists, write one. This is legitimate and
underused.

The idea: write the simplest possible correct version of the behaviour, even
if it is slow. Use it as the oracle for the production implementation. The
reference does not need to be efficient, elegant, or production-quality. It
needs to be obviously correct.

### Example: run-length encoding

The production implementation is an optimised single-pass encoder. The
reference is a naive two-pass version:

```python
def rle_reference(data: bytes) -> list[tuple[int, int]]:
    result = []
    i = 0
    while i < len(data):
        byte = data[i]
        count = 1
        while i + count < len(data) and data[i + count] == byte:
            count += 1
        result.append((byte, count))
        i += count
    return result
```

The harness feeds the same `data` to both and compares the output. The
reference is O(n) but trivially correct. The production implementation is
optimised and suspect. Any divergence is a bug in the production code.

The reference should live in the test directory, not in production code, and
should be marked as a test-only oracle. It is not shipped.

---

## Cross-language pairing

When the two implementations are in different languages, the harness must cross
a language boundary. The options, in order of preference:

| Method | Speed | Complexity | When to use |
|--------|-------|-----------|-------------|
| In-process FFI (cgo, PyO3, napi) | Fast | High | When the languages share a process model and FFI bindings exist |
| Shared library (C ABI) | Fast | Medium | When both languages can load a `.so`/`.dylib` |
| Subprocess per input | Very slow | Low | When no FFI is available; use only for small corpora |
| Golden differential | Fast | Medium | Run one side offline, commit outputs, compare against goldens at test time |

**Subprocess per input** is 1000x slower than in-process and will not explore
meaningfully under a fuzzer. Use it only for fixed corpora, not for
coverage-guided runs.

**Golden differential** is a fallback: run the reference implementation over a
fixed corpus, commit the outputs as goldens, and have the production side's
test compare against the goldens. This is not coverage-guided on the reference
side, but it catches divergence on the fuzzed inputs, which is the parity
property that matters.

### The cost of the boundary

Every language boundary introduces serialisation and deserialisation, which
is itself a source of divergence. Ensure the comparison is on the logical
output, not on the serialised form, unless byte-identical serialisation is the
property under test.

---

## The self-pairing trap

The most common trap: pairing an implementation against itself through a thin
wrapper.

```python
def side_a(data):
    return production_encode(data)

def side_b(data):
    return production_encode(data)  # same function, different name
```

This passes assurance 2 trivially (both sides are identical, so they always
agree) and fails assurance 3 (a mutant injected into `production_encode`
affects both sides equally, so no divergence is reported).

A more subtle variant:

```python
def side_b(data):
    return list(production_encode(data))  # wraps the output in list()
```

This is still self-pairing. The `list()` wrapper does not introduce an
independent implementation; it adds a no-op conversion. A mutant in
`production_encode` is invisible because both sides call the same code.

**Detection.** Assurance 3 catches this: inject a mutant into one side and
the harness reports no divergence. The sensitivity check is specifically
designed to detect self-pairing, because it is the failure mode that makes a
differential harness quietly useless.

**Prevention.** The two sides must be independent code paths. If they share a
function, that function is not being tested; it is being assumed. The reference
must be a separate implementation, even if it is a brute-force version written
for the purpose.
