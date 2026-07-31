<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Relation catalogue

This is where the agent gets ideas for properties. Each relation has a shape,
an applicability criterion, a concrete code example, and the mutant class it
discriminates. Pick one relation per target function.

Metamorphic relations are properties with a particular shape: transform the
input in a way whose effect on the output is predictable without knowing the
correct output. They use the same filter as any other property. LLMorph
(arXiv:2511.02108) and the MT+LLM systematic review (arXiv:2605.13898) show
that LLMs are effective at proposing metamorphic relations, but the same
vacuity and soundness problems apply. The filter does not relax for them.

---

## 1. Round-trip

**Shape.** `decode(encode(x)) == x`

**Applies when.** A function has an inverse. Codecs, serialisers, compressors,
parsers with a printer.

**Example (Hypothesis).**

```python
@given(st.binary())
def test_round_trip(data):
    assert decode(encode(data)) == data
```

**Lossy variant.** When the codec is lossy, the weaker form holds:
`encode(decode(encode(x))) == encode(x)`. This is the correct relation for
normalisers and canonicalisers that collapse distinctions.

**Mutant class discriminated.** Arithmetic swap in the codec, off-by-one in
buffer indexing, literal substitution in a magic byte, dropped transform step.

---

## 2. Idempotence

**Shape.** `f(f(x)) == f(x)`

**Applies when.** The function converges to a fixed point. Normalisers,
canonicalisers, sort functions, deduplicators, truncators.

**Example (proptest).**

```rust
proptest! {
    #[test]
    fn idempotent(s in "[a-z]+") {
        let once = normalise(&s);
        let twice = normalise(&once);
        prop_assert_eq!(once, twice);
    }
}
```

**Mutant class discriminated.** Conditional negation (the guard that checks
"already normalised" is flipped), truthiness substitution, extra transform
applied on second call.

---

## 3. Commutativity

**Shape.** `f(a, b) == f(b, a)`

**Applies when.** Argument order should not matter. Set union, map merge,
addition, max/min, distance functions.

**Example (fast-check).**

```typescript
fc.assert(fc.property(fc.integer(), fc.integer(), (a, b) => {
    return merge(a, b) === merge(b, a);
}));
```

**Mutant class discriminated.** Argument swap, asymmetric branch (a guard
checks only the first argument), operator swap in a symmetric operation.

---

## 4. Associativity

**Shape.** `f(f(a, b), c) == f(a, f(b, c))`

**Applies when.** Grouping should not matter. Addition, multiplication, string
concatenation, set union, map merge.

**Example (Hypothesis).**

```python
@given(st.integers(), st.integers(), st.integers())
def test_associative(a, b, c):
    assert combine(combine(a, b), c) == combine(a, combine(b, c))
```

**Mutant class discriminated.** Argument swap, off-by-one in accumulation,
truncation that depends on evaluation order.

---

## 5. Identity and absorbing elements

**Shape.** `f(x, identity) == x` and `f(x, absorbing) == absorbing`

**Applies when.** The function has a special element. Addition (identity 0),
multiplication (identity 1, absorbing 0), string concatenation (identity ""),
set union (identity empty set).

**Example (jqwik).**

```java
@Property
void identityHolds(@ForAll int x) {
    Assertions.assertEquals(x, add(x, 0));
}
```

**Mutant class discriminated.** Boundary flip in a comparison against the
identity constant, literal substitution of the identity value, default
argument mutation.

---

## 6. Permutation invariance

**Shape.** `f(permute(x)) == f(x)`

**Applies when.** The output should not depend on input order. Sum, product,
sort, set operations, histogram.

**Example (proptest).**

```rust
proptest! {
    #[test]
    fn sum_permutation_invariant(v in prop::collection::vec(1..1000i32, 1..20)) {
        let mut shuffled = v.clone();
        shuffled.shuffle(&mut thread_rng());
        prop_assert_eq!(sum(&v), sum(&shuffled));
    }
}
```

**Mutant class discriminated.** Comparison flip that makes sort unstable,
iteration mutation (`break` to `continue`), accumulator initialisation error.

---

## 7. Order invariance vs order dependence

**Shape.** If the function should be order-invariant, assert `f(permute(x)) ==
f(x)`. If it should be order-dependent, assert `f(sorted(x)) != f(reverse(x))`
for inputs where order matters.

**Applies when.** Distinguishing stable and unstable behaviour. A priority
queue should be order-dependent on insertion order; a set union should not.

**Mutant class discriminated.** Comparison flip, sort-key mutation, conditional
negation in a stability-preserving branch.

---

## 8. Monotonicity

**Shape.** `a <= b` implies `f(a) <= f(b)` (non-decreasing) or `f(a) >= f(b)`
(non-increasing).

**Applies when.** The function preserves or reverses ordering. Ranking,
scoring, compression ratio, cumulative sums.

**Example (Hypothesis).**

```python
@given(st.floats(allow_nan=False, allow_infinity=False),
       st.floats(allow_nan=False, allow_infinity=False))
def test_monotone(a, b):
    assume(not (math.isnan(a) or math.isnan(b)))
    if a <= b:
        assert score(a) <= score(b)
```

Note: `assume` here is legitimate only because the precondition (non-NaN) is
nearly always satisfied. If the float generator never emits NaN, the assume is
free. If it does, construct the generator to exclude NaN instead.

**Mutant class discriminated.** Comparison boundary flip, arithmetic swap in a
cumulative sum, sign error in a gradient.

---

## 9. Scaling and homomorphism

**Shape.** `f(a * x) == a * f(x)` (linearity) or `f(scale(x, k)) == scale(f(x),
k)` (homomorphism).

**Applies when.** The function respects a structural mapping. Linear algebra,
signal processing, geometric transforms, unit conversion.

**Mutant class discriminated.** Arithmetic swap (`*` to `/`), literal
substitution in a scaling factor, dropped transform step.

---

## 10. Oracle vs slow reference

**Shape.** `f_fast(x) == f_slow(x)`, where `f_slow` is an obviously correct,
unoptimised implementation.

**Applies when.** A fast path exists alongside a correct path. Optimised
parsers, cached lookups, vectorised operations, shortcut algorithms.

**Example (Hypothesis).**

```python
def slow_sum(xs):
    total = 0
    for x in xs:
        total += x
    return total

@given(st.lists(st.integers(), max_size=100))
def test_fast_matches_slow(xs):
    assert fast_sum(xs) == slow_sum(xs)
```

**Mutant class discriminated.** Every class. The slow reference is an
independent implementation, so any mutant that changes the fast path's output
is caught. This is the strongest relation when a reference exists.

**Note.** When a second production implementation exists (not a toy reference),
this becomes differential testing. Defer to `differential-bootstrap`, whose
oracle is strictly stronger because it tests two real implementations against
each other rather than against an invented reference.

---

## 11. Invariant preservation across state mutation

**Shape.** After applying any valid operation, an invariant of the state still
holds.

**Applies when.** Stateful systems with invariants. A stack is never empty
after push; a map's keys are unique after insert; a counter never goes negative
after decrement-if-positive.

**Example (Hypothesis RuleBasedStateMachine).**

```python
from hypothesis.stateful import RuleBasedStateMachine, rule, invariant

class CounterModel(RuleBasedStateMachine):
    def __init__(self):
        self.value = 0

    @rule(n=st.integers(min_value=1, max_value=10))
    def increment(self, n):
        self.value += n

    @invariant()
    def non_negative(self):
        assert self.value >= 0
```

**Mutant class discriminated.** Conditional negation in a guard, arithmetic
swap in a decrement, default mutation in a clamp.

See `references/stateful.md` for the full treatment of model-based testing.

---

## 12. Conservation

**Shape.** A quantity is conserved across the operation. Count, sum, set
membership, mass, energy.

**Example (Hypothesis).**

```python
@given(st.lists(st.integers(min_value=0, max_value=100), max_size=50))
def test_count_conserved(xs):
    result = filter_positive(xs)
    assert len(result) + count_non_positive(xs) == len(xs)
```

**Mutant class discriminated.** Off-by-one in a filter, dropped element in
iteration, boundary flip in a positivity check.

---

## 13. Error-path relations

**Shape.** An invalid input must raise, and must raise the declared type.

**Applies when.** The function documents a contract on invalid inputs.
Validation, parsing, decoding.

**Example (fast-check).**

```typescript
fc.assert(fc.property(fc.string().filter(s => !isValid(s)), s => {
    expect(() => parse(s)).toThrow(ParseError);
}));
```

Note: the filter here has a high rejection rate if most strings are valid.
Construct invalid inputs by transformation instead: take a valid string and
inject a known-bad byte.

**Mutant class discriminated.** Exception-handler mutation (`except (A, B)`
becomes `except A`), guard removal, error-type substitution.

---

## 14. Boundary relations

**Shape.** The function behaves correctly at the boundary of its domain.
Empty collections, zero, one element, maximum/minimum values, off-by-one
boundaries.

**Example (Hypothesis).**

```python
@given(st.lists(st.integers()))
def test_empty_list_boundary(xs):
    result = process(xs)
    # process of empty list is a specific value, not a crash
    if not xs:
        assert result == EMPTY_RESULT
```

**Mutant class discriminated.** Boundary flip (`<` to `<=`), off-by-one in
slicing, default mutation in an empty-collection guard.

---

## 15. Metamorphic relations

**Shape.** Transform the input in a way whose effect on the output is
predictable without knowing the correct output: `f(T(x)) == M(f(x))`, where T
is an input transform and M is the predicted output transform.

**Applies when.** No oracle exists, but the relation between inputs can be
stated. This is the highest-value relation when the correct output is
unknown or expensive to compute.

**Examples.**

| Transform T on input | Predicted transform M on output | Application |
|----------------------|--------------------------------|-------------|
| Add constant c to all elements | Output shifts by c | Signal processing, statistical aggregation |
| Scale all elements by k | Output scales by k | Linear functions, unit conversion |
| Reverse the input | Output is reversed | Reversible transforms |
| Duplicate every element | Output is duplicated | Deduplication, compression ratio |
| Permute elements | Output unchanged or permuted correspondingly | Order-invariant functions |

**Example (Hypothesis).**

```python
@given(st.lists(st.floats(allow_nan=False, allow_infinity=False), min_size=1))
def test_metamorphic_shift(xs):
    c = 10.0
    shifted = [x + c for x in xs]
    assert mean(shifted) == pytest.approx(mean(xs) + c)
```

The prediction (`mean + c`) is derived from the structure of `mean`, not from
running a reference. This is what makes it metamorphic: you never need to know
the correct mean, only the relation between inputs.

**Mutant class discriminated.** Arithmetic swap in the aggregation, dropped
element, scaling error, off-by-one in normalisation.

**Evidence.** LLMorph (arXiv:2511.02108) demonstrates LLM-generated
metamorphic relations for compiler and scientific software testing. The MT+LLM
systematic review (arXiv:2605.13898) surveys the broader landscape. Both
confirm that metamorphic relations are just properties with a particular shape
and are subject to the same vacuity and soundness filters.
