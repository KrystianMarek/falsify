<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# The normalisation catalogue

Each entry states the comparison problem, the correct narrow normalisation, the
over-broad normalisation people reach for, and what class of injected mutant
the over-broad version hides.

Assurance 3 must be run WITH normalisation active. A normalisation hole is
detected as a mutant the harness could not see.

---

## Float comparison

**Problem.** Two implementations produce floats that differ in the last bits
due to different evaluation order or different math libraries.

**Correct normalisation.** Relative epsilon with a floor:

```python
def floats_match(a, b, *, rel=1e-9, abs_floor=1e-15):
    if a == b:
        return True
    if math.isnan(a) and math.isnan(b):
        return True
    return abs(a - b) <= max(rel * max(abs(a), abs(b)), abs_floor)
```

Use ULP (unit in the last place) comparison when the values are known to be
near-identical, or relative epsilon when the values may differ in magnitude.

**Over-broad.** A blanket `abs(a - b) < 1e-6`. This hides:
- off-by-one errors in the last digit of a computed value;
- sign errors on small magnitudes;
- any mutant that changes the result by less than 1e-6, which includes most
  arithmetic operator mutations (`+` to `-` on small values, `*` to `/` on
  values near 1).

---

## NaN and signed zero

**Problem.** `NaN != NaN` in IEEE 754. Signed zero: `0.0 == -0.0` but
`copysign(1, 0.0) != copysign(1, -0.0)`.

**Correct normalisation.**

```python
def float_norm(x):
    if math.isnan(x):
        return ("NaN",)
    if x == 0.0:
        return ("zero", math.copysign(1, x))
    return x
```

Compare normalised forms.

**Over-broad.** Treating all NaN as equal without checking the sign bit, or
treating `0.0` and `-0.0` as equal without checking `copysign`. This hides:
- mutants that flip the sign of a zero result;
- mutants that produce NaN where a real number was expected (if NaN is treated
  as "don't care").

---

## Map and set iteration order

**Problem.** Two implementations produce the same logical map or set but with
different iteration order.

**Correct normalisation.** Sort by key before comparing, or compare as sets:

```python
def map_norm(m):
    return sorted(m.items())

def set_norm(s):
    return sorted(s)
```

**Over-broad.** Comparing the string representation (`str(dict_a) == str(dict_b)`).
In Python 3.7+ dict preserves insertion order, so this passes only if insertion
order matches, which is not the logical property under test. Worse, converting
to a sorted string and then comparing with a tolerance hides:
- mutants that drop a key (the key is simply absent from the string);
- mutants that swap keys and values (if the string comparison is order-
  insensitive).

---

## JSON key ordering

**Problem.** Two serialisers produce the same JSON object but with keys in a
different order.

**Correct normalisation.** Parse both JSON strings and compare the parsed
objects, or canonicalise with sorted keys:

```python
import json
def json_norm(s):
    return json.dumps(json.loads(s), sort_keys=True, separators=(",", ":"))
```

**Over-broad.** Comparing the raw JSON strings. This hides:
- mutants that change the key order (trivially, but also mutants that change
  whitespace or separator style, which may be a real divergence in a
  canonical-format protocol);
- mutants that add a redundant key (if the comparison is substring-based).

---

## Timestamps and durations

**Problem.** Two implementations produce timestamps in different formats (ISO
8601 with vs without timezone, epoch seconds vs epoch milliseconds).

**Correct normalisation.** Parse both into a canonical form (epoch seconds as
a float, or a timezone-aware datetime) and compare with float tolerance.

**Over-broad.** Comparing the string representation, or comparing only the
date portion. This hides:
- mutants that truncate the subsecond portion;
- mutants that use the wrong timezone offset;
- mutants that confuse seconds and milliseconds (off by 1000x, but the date
  portion matches).

---

## Error type versus error message

**Problem.** Both sides raise on invalid input, but the error message text
differs.

**Correct normalisation.** Compare the error type or category, not the
message:

```python
def error_norm(exc):
    return type(exc).__name__
```

If the error carries a structured code, compare that instead.

**Over-broad.** Comparing the full message string, or worse, catching all
exceptions and treating "both raised" as agreement. This hides:
- mutants that raise the wrong error type (e.g. `ValueError` instead of
  `TypeError`);
- mutants that raise on valid input (both sides raise, so they "agree", but
  the input should have succeeded);
- mutants that swallow an error and return a default.

---

## Unicode normalisation

**Problem.** Two implementations produce the same logical string but with
different Unicode normalisation forms (NFC vs NFD, or composed vs decomposed
characters).

**Correct normalisation.** Normalise both to NFC (or NFD) before comparing:

```python
import unicodedata
def unicode_norm(s):
    return unicodedata.normalize("NFC", s)
```

**Over-broad.** Lowercasing and stripping, or comparing only the ASCII
portion. This hides:
- mutants that change the normalisation form (a real bug if the output format
  specifies one form);
- mutants that drop non-ASCII characters;
- mutants that change case (case-folding is locale-dependent and not always
  reversible).

---

## Line endings and trailing whitespace

**Problem.** Two implementations produce the same text but with different line
endings (`\n` vs `\r\n`) or trailing whitespace.

**Correct normalisation.** Normalise line endings and strip trailing
whitespace per line:

```python
def text_norm(s):
    return "\n".join(line.rstrip() for line in s.replace("\r\n", "\n").split("\n"))
```

**Over-broad.** Stripping all whitespace, or comparing only the first N
characters. This hides:
- mutants that change indentation (significant in Python or YAML);
- mutants that truncate the output;
- mutants that add or remove blank lines (significant in format-sensitive
  contexts like patches or diffs).

---

## Integer overflow and wrapping semantics

**Problem.** One implementation uses arbitrary-precision integers (Python),
the other uses fixed-width (C, Rust `u32`). The same arithmetic produces
different results on overflow.

**Correct normalisation.** Apply the fixed-width mask explicitly:

```python
def int_norm(x, bits=32):
    mask = (1 << bits) - 1
    return x & mask
```

Compare the masked values. Document the width in the normalisation declaration.

**Over-broad.** Comparing as Python integers without masking. This hides:
- mutants that change the overflow behaviour (wrapping vs saturating vs
  panicking);
- mutants that change the bit width (`u32` to `u16`);
- mutants that sign-extend where they should zero-extend.

---

## Locale-dependent formatting

**Problem.** One implementation formats numbers or dates using the system
locale, the other uses a fixed locale.

**Correct normalisation.** Set the locale explicitly in both sides, or parse
the formatted output back into a structured value and compare that.

**Over-broad.** Ignoring the formatted output entirely and comparing only the
input. This hides:
- mutants that change the format string;
- mutants that use the wrong locale;
- mutants that produce malformed output that happens to parse to the same
  value.

---

## Declaring the normalisation layer

The harness must declare its normalisation as an explicit, inspectable
function, not inline in the comparison. This makes assurance 5 checkable: the
declaration is the list of normalisations applied, and assurance 3 tests each
one by injecting mutants that the normalisation could hide.

A normalisation layer that is implicit (scattered across the harness) is not
covered by assurance 3, because the agent cannot enumerate what to test. Make
it explicit.
