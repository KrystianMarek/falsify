<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Breaking changes, organised by change class

What actually breaks consumers, including the subtle cases people miss. Each
class names the change, the direction that is safe, the direction that breaks,
and the cases that are easy to overlook.

---

## Type widening and narrowing

| Direction | Parameter | Return |
|-----------|-----------|--------|
| Widening (more permissive) | safe: accepts a wider input set | breaking: callers receive a wider type |
| Narrowing (more restrictive) | breaking: callers may send now-rejected input | safe: callers receive a narrower, more specific type |

This is contravariance in parameters and covariance in returns. The subtle
case: narrowing a return type from `List` to `ArrayList` is safe in Java
because every `ArrayList` is a `List`. Widening a return from `ArrayList` to
`List` is breaking because callers that depended on `ArrayList`-specific
methods no longer compile.

The easy-to-miss case: widening a parameter from `String` to `CharSequence`
is safe for existing callers but breaks any caller that passed `null` if the
new implementation does not accept `null`.

---

## Required fields

| Change | Direction | Breaking? |
|--------|-----------|-----------|
| Add a required request field | additive to schema, breaking to clients | yes |
| Add an optional request field | additive | no |
| Remove a required response field | subtractive | yes |
| Add a required response field | additive to schema, breaking to strict parsers | yes, under strict mode |

Adding a required request field is the most common breaking change in API
evolution. Existing clients do not send it, and the server now rejects them.
oasdiff flags this; manual review often misses it because the field is
"new" and therefore feels additive.

---

## Defaults

Changing a default value is not a structural change, so no diff tool catches
it. It is breaking for any consumer that relied on the old default without
explicitly setting it. Document every default change as a potential breaking
change, even when the field remains optional.

---

## Enum variants

| Change | Breaking? | Why |
|--------|-----------|-----|
| Remove a variant | yes | consumers that handle that variant break |
| Add a variant | yes, in some languages | exhaustive matches in Rust and some codegen break |

Adding an enum variant is breaking in Rust because `match` is exhaustive.
It is also breaking for protobuf consumers that use exhaustive switch on
enum values, and for OpenAPI consumers that validate against an enum
schema. This is the most frequently missed breaking change.

---

## Protobuf field renumbering

Renumbering a field is always breaking at the wire level, even if the field
name and type are unchanged. The wire format carries the field number, not
the name, so a renumbered field is read as a different field by any existing
client.

Removing a field without adding its number to `reserved` is breaking because
a future field can reuse the number, and old clients will misparse it. `buf
breaking` catches both; manual review often catches the removal but not the
renumbering.

Reserved ranges are the fix: add the old number to `reserved` before removing
the field, and never reuse a reserved number.

---

## JSON additive changes

Adding a field to a JSON response is additive for lenient parsers, but breaks
strict parsers that reject unknown fields. This affects:

- Java clients using `@JsonInclude(Include.NON_NULL)` with strict deserialisers
- Go clients using `json.NewDecoder().DisallowUnknownFields()`
- Protocol-level proxies that validate against a fixed schema

The fix is not to stop adding fields, but to document the strict-parser policy
and to test against a strict consumer in CI.

---

## Error codes and shapes

Changing an error code from 404 to 400, or changing the error response body
shape, is breaking for any consumer that switches on the code or parses the
body. No diff tool catches this because it is semantic. Review checklist:

- Did any error code change?
- Did any error response schema change?
- Did any error message format change?

---

## Pagination and ordering

Changing the default page size, the maximum page size, the sort order of
results, or the cursor format is breaking for any consumer that paginates or
relies on ordering. No diff tool catches this. Document every change to
pagination or ordering semantics as a potential breaking change.

---

## Rust auto-trait leakage

Adding `Send` or `Sync` to a return type, or removing it, is breaking because
consumers may rely on the auto-trait being present (to send across threads) or
absent (to pin to a thread). The auto-trait is inferred from the type's
constituent parts, so changing a private field can change the auto-trait of a
public return type without any `pub` signature change.

`cargo-semver-checks` detects some of these. Sealed traits prevent downstream
implementations, which is a non-breaking design choice, but removing a seal
is breaking because it allows new implementations that may violate invariants.

---

## Python `__all__` and keyword-only parameters

| Change | Breaking? |
|--------|-----------|
| Remove a name from `__all__` | yes, for `from pkg import *` callers |
| Remove a re-exported function | yes, for direct import callers |
| Add a keyword-only parameter with a default | no, unless a caller passes by position |
| Change a positional parameter to keyword-only | yes, for positional callers |

`griffe` checks `__all__` and public function signatures. The easy-to-miss
case is removing a re-export: `pkg/__init__.py` that does
`from .sub import func` creates a public name, and removing the re-export
breaks `from pkg import func` even though `func` still exists in `pkg.sub`.

---

## SemVer minor releases that are breaking in practice

SemVer says minor releases are backwards-compatible, but in practice:

- A minor release that adds a required request field is breaking for clients.
- A minor release that adds an enum variant is breaking for exhaustive-match
  consumers.
- A minor release that changes a default is breaking for clients that relied
  on the old default.
- A minor release that narrows an accepted input range is breaking for clients
  that sent the now-rejected input.

The SemVer contract is about the version number, not about the actual
compatibility. A breaking-change gate that checks the diff, not the version
number, is the only reliable signal. This is the core argument for this skill:
do not trust the version number; trust the diff.
