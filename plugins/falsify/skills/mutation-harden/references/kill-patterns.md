<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Kill patterns by mutant operator

Generic instructions to "write tests that kill the mutants" reliably produce
redundant, low-value tests. Operator-specific recipes do not. Find the operator
class of the surviving mutant, apply the recipe, write **one** test.

If the repository ships its own patterns document, it wins over this file.

---

## 1. Comparison boundary flip

`<` becomes `<=`, `>` becomes `>=`, `==` becomes `!=`.

**Recipe.** Pin **both** sides of the boundary. One test at the exact boundary
value and one at boundary +/- the smallest representable step. A test that only
exercises a value far from the boundary cannot distinguish the operators.

```python
def test_lease_expires_exactly_at_deadline():
    assert lease.is_expired(at=lease.deadline) is True

def test_lease_live_one_tick_before_deadline():
    assert lease.is_expired(at=lease.deadline - TICK) is False
```

For float boundaries, pin with the smallest step the domain actually uses, not
`sys.float_info.epsilon`.

---

## 2. Boolean operator swap

`and` becomes `or`, `&&` becomes `||`, and the inverse.

**Recipe.** Two tests, each satisfying exactly one operand. Under `and` both
must be false-y results; under `or` one is truthy. A test where both operands
are true, or both false, cannot distinguish them.

```python
def test_rejects_when_only_token_valid():
    assert authorize(token_valid=True, role_ok=False) is False

def test_rejects_when_only_role_ok():
    assert authorize(token_valid=False, role_ok=True) is False
```

---

## 3. Conditional negation / branch removal

`if cond` becomes `if not cond`, or the guard is deleted.

**Recipe.** Assert the observable consequence of **both** branches, not just the
happy path. If the guard exists to prevent an action, assert the action did not
happen (mock call count zero), not merely that no exception was raised.

---

## 4. Numeric and string literal substitution

`0` becomes `1`, `1` becomes `2`, `"x"` becomes `"XX"`, `n` becomes `n+1`.

**Recipe.** Assert the literal's effect, not its presence. For a retry count,
assert the exact number of attempts. For a buffer size, assert the exact
truncation point. For a status code, assert the code. Never assert
`result is not None`.

```python
def test_retries_exactly_three_times():
    assert transport.attempts == 3
```

If the literal is genuinely cosmetic (a log message, an ANSI escape), it is a
candidate for `EQUIV`, not for a test.

---

## 5. Truthiness substitution

`if x:` becomes `if not x:`; `return x` becomes `return not x`; a value is
replaced by `None`, `""`, `0`, or `[]`.

**Recipe.** Drive the function with an input whose truthiness is the *only*
difference, and assert the branch actually taken. This is the largest survivor
class in most Python codebases and the one most often "fixed" with a test that
does not actually bind.

---

## 6. Off-by-one in slicing and indexing

`s[1:]` becomes `s[2:]`, `range(n)` becomes `range(n+1)`, `-1` becomes `-2`.

**Recipe.** Use an input short enough that the off-by-one changes the result.
Slicing a 100-byte buffer will not distinguish `[1:]` from `[2:]` unless you
assert the exact bytes. Assert the exact output, byte for byte.

---

## 7. Argument and keyword defaults

`def f(x, strict=True)` becomes `strict=False`; `validate=True` becomes
`validate=False` in a call.

**Recipe.** Call the function **without** the argument and assert the default
behaviour. A mutant in a default is invisible to every call site that passes the
argument explicitly. If every call site passes it explicitly and the default is
unreachable, this is `EQUIV` - and that is the single most common legitimate
equivalence class.

Security-relevant defaults (`verify=`, `validate=`, `strict=`, `secure=`) must
always get the default-omitted test; never accept them as equivalent.

---

## 8. Exception-handler mutations

`except (A, B)` becomes `except A`; `raise` becomes `pass`; a `suppress()`
tuple loses a member.

**Recipe.** Trigger each exception type in the tuple separately and assert the
recovery behaviour. If one member is a subclass of another, dropping it is a
genuine no-op and belongs in `EQUIV` with that reasoning recorded.

---

## 9. Return-value mutations

`return x` becomes `return None`; a dict key is renamed; a tuple order flips.

**Recipe.** Assert the full shape of the return value, not one field. For a
diagnostics dict, assert the exact key set. For a tuple, assert positionally.

---

## 10. Logging and diagnostic calls

`logger.warning(...)` becomes `logger.error(...)` or the argument changes.

**Recipe.** If the log line is part of the operational contract (an alert fires
on it, a runbook greps it), assert it: capture logs and assert level plus the
structured fields. If it is not part of any contract, this is `EQUIV` - record
"log text is not consumed by any assertion, alert, or runbook" as the reason.

Decide this once per repository and be consistent. Repositories with
`check_event_literals`-style gates have already declared log event names to be
contract, so they must be asserted.

---

## 11. Type-erasure no-ops

`typing.cast(T, x)` becomes `x`; a Rust `as` cast is removed; a TypeScript
`as T` assertion is dropped.

**Recipe.** None. These are unkillable by construction at runtime. They are
`EQUIV`. Do not write a test.

---

## 12. Arithmetic operator swap

`+` becomes `-`, `*` becomes `/`, `%` becomes `//`.

**Recipe.** Pick operands where the operators differ. `2 + 2` and `2 * 2` are
identical; `2 + 3` and `2 * 3` are not. Avoid `0` and `1` operands entirely.
For modulo on angles or wrap-around counters, test a value that actually wraps.

---

## 13. Collection and iteration mutations

`break` becomes `continue`; `all()` becomes `any()`; a `sorted()` key changes;
`.pop()` default is altered.

**Recipe.** Use a collection of at least three elements with a distinguishing
order, where the first element does not determine the answer. Two-element
collections frequently fail to distinguish `all` from `any`.

---

## 14. Concurrency and ordering mutations

A lock is removed, an `await` is dropped, a timeout value changes.

**Recipe.** Prefer a deterministic fake clock and an explicitly interleaved
schedule over sleeps. A test that kills a lock-removal mutant by racing real
threads is itself flaky and will fail assurance check 3. If the mutation cannot
be killed deterministically, say so and escalate rather than shipping a flaky
test.

---

## Cross-cutting rules

- **One mutant, one test.** If a test kills several mutants, that is a bonus,
  not a target.
- **Assert behaviour, not implementation.** A test that asserts a private
  attribute kills the mutant and blocks the next refactor.
- **Security invariants are asserted behaviourally.** For a constant-time
  comparison, assert rejection of a near-miss input; do not assert that
  `hmac.compare_digest` was called.
- **Name the test for the behaviour**, using the repository's existing naming
  convention. Never name it after a mutant id.
- **Prefer extending an existing test file** over creating a new one, unless the
  repository's convention is a dedicated kill-suite per module.
