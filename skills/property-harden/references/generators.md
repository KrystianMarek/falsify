<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Generators by framework

The central lesson of property-based testing: construct valid inputs by
transformation, not by rejection. `assume()` and `filter()` discard generated
values that do not meet a precondition; when the precondition is restrictive,
most of the example budget is spent generating and then throwing away inputs
that never reach the assertion. That is a vacuous property. The fix is to build
the generator so it only produces valid inputs: compose smaller generators,
map over the output, or use a weighted choice. Filter only as a last resort,
and never without checking the rejection rate in `property_assurance.py stats`.

---

## Python / Hypothesis

### Custom generator

```python
from hypothesis import given, strategies as st

# Good: construct by transformation
def even_integers():
    return st.integers(min_value=0, max_value=1000).map(lambda n: n * 2)

@given(even_integers())
def test_property(n):
    assert n % 2 == 0
```

### Constrain without filter

```python
# Bad: 50% rejection rate
st.integers().filter(lambda n: n % 2 == 0)

# Good: construct
st.integers(min_value=0).map(lambda n: n * 2)

# Bad: generate a sorted pair by filtering
st.tuples(st.integers(), st.integers()).filter(lambda t: t[0] <= t[1])

# Good: construct from one int and a delta
st.integers().flatmap(lambda a: st.tuples(st.just(a), st.integers(min_value=a)))
```

For composite strategies, `st.builds` constructs an object from sub-strategies
without filtering:

```python
@st.composite
def valid_records(draw):
    n = draw(st.integers(min_value=1, max_value=100))
    items = draw(st.lists(st.text(), min_size=n, max_size=n))
    return {"count": n, "items": items}
```

### Statistics

Run with `--hypothesis-show-statistics`:

```bash
python -m pytest tests/test_property.py --hypothesis-show-statistics
```

Output includes passing/failing/invalid example counts and event percentages:

```
  200 passing examples, 0 failing examples, 150 invalid examples
  Events:
    * 75.0%, input was even
    * 25.0%, input was odd
```

`invalid` is the reject count. Use `event()` in the test body to label branches:

```python
from hypothesis import event

@given(st.integers())
def test_with_events(n):
    if n > 0:
        event("positive")
    elif n < 0:
        event("negative")
    else:
        event("zero")
    ...
```

### Example count and seed

```bash
python -m pytest tests/test_property.py --hypothesis-seed=12345
```

Or set `max_examples` on a per-property basis:

```python
from hypothesis import settings

@given(...)
@settings(max_examples=500)
def test_property(...):
    ...
```

The environment variable `PROPERTY_EXAMPLES` is read by
`property_assurance.py` and injected as `HYPOTHESIS_MAX_EXAMPLES` if the test
reads it. Prefer `--hypothesis-seed` for reproducibility.

### Regression corpus

Hypothesis stores falsifying examples in `.hypothesis/examples/`. To replay a
specific failure, the test emits a `@reproduce_failure` decorator on stderr.
Copy that decorator into the test file and re-run to reproduce:

```python
@reproduce_failure('6.100.0', b'...')
def test_property(...):
    ...
```

### Reproduce a recorded failure

```bash
python -m pytest tests/test_property.py --hypothesis-seed=<seed>
```

The `@reproduce_failure` line printed on failure contains the exact bytes;
applying it guarantees the same example is generated.

---

## TypeScript / fast-check

### Custom generator

```typescript
import fc from 'fast-check';

const evenInteger = fc.integer({ min: 0, max: 1000 }).map(n => n * 2);
```

### Constrain without filter

```typescript
// Bad: high rejection rate
fc.integer().filter(n => n >= 0)

// Good
fc.integer({ min: 0 })

// Bad: sorted pair by filtering
fc.tuple(fc.integer(), fc.integer()).filter(([a, b]) => a <= b)

// Good: construct
fc.integer().chain(a => fc.integer({ min: a }).map(b => [a, b] as const))
```

For structured data, `fc.record` builds objects from sub-arbitraries without
filtering.

### Statistics

fast-check reports precondition failures when a property aborts:

```
Ran 100 time(s), got 80 pre-condition failures
```

For branch coverage, wrap values in `fc.statistics`:

```typescript
fc.assert(fc.property(fc.integer(), n => {
  fc.statistics(n > 0, 'positive vs non-positive');
  ...
}));
```

The `FALSIFY_STATS` escape hatch works for frameworks whose native statistics
are not parseable. Print a line of the form:

```
FALSIFY_STATS {"examples_run": 200, "examples_rejected": 5, "distinct_observed": 150}
```

### Example count and seed

```typescript
fc.assert(fc.property(arb, prop), { numRuns: 500, seed: 12345 });
```

### Regression corpus

fast-check does not persist a corpus by default. On failure it prints
`seed: <n>, path: "<string>"`. Re-run with those values to reproduce:

```typescript
fc.assert(fc.property(arb, prop), { seed: <n>, path: "<string>" });
```

### Reproduce a recorded failure

```typescript
fc.assert(fc.property(arb, prop), { seed: 12345, path: "0:1:2:3" });
```

---

## Rust / proptest

### Custom generator

```rust
proptest! {
    #[test]
    fn test_even(n in 0..1000i32.prop_map(|x| x * 2)) {
        prop_assert!(n % 2 == 0);
    }
}
```

### Constrain without filter

proptest's `prop_filter` is the rejection mechanism. Prefer `prop_map` and
range constraints:

```rust
// Bad
any::<i32>().prop_filter("even", |n| n % 2 == 0)

// Good
(0..1000i32).prop_map(|x| x * 2)
```

For collections with a size relationship:

```rust
// A vector whose length equals the first element
let len = 1..100u32;
len.prop_flat_map(|n| {
    prop::collection::vec(any::<i32>(), n as usize)
})
```

### Statistics

proptest prints reject counts only on failure:

```
  successes: 198
  local rejects: 2
  global rejects: 0
```

For non-failure statistics, emit a `FALSIFY_STATS` line from the test body:

```rust
println!("FALSIFY_STATS {{\"examples_run\": 200, \"examples_rejected\": 2}}");
```

### Example count and seed

```rust
proptest! {
    #![proptest_config(ProptestConfig {
        cases: 500,
        .. ProptestConfig::default()
    })]
    #[test]
    fn test_property(...) { ... }
}
```

Environment variable: `PROPTEST_CASES=500`.

Seed: proptest accepts a seed via the `PROPTEST_SEED` environment variable or
the `--seed` flag on the test binary. The property-assurance script exports
`PROPERTY_SEED` for frameworks that read it.

### Regression corpus

proptest saves failures to `proptest-regressions/<test-name>.txt`:

```
cc 1234567890abcdef
```

To replay, run the test binary with `--seed <value>` or re-run the same test;
proptest replays from the regression file automatically.

### Reproduce a recorded failure

```bash
cargo test -- --seed 1234567890abcdef
```

Or delete the regression file to stop replaying.

### quickcheck

quickcheck has no `filter`; use `Arbitrary` implementations that only produce
valid values:

```rust
#[derive(Clone, Debug)]
struct Even(i32);

impl quickcheck::Arbitrary for Even {
    fn arbitrary(g: &mut quickcheck::Gen) -> Self {
        let n = i32::arbitrary(g);
        Even(n * 2)
    }
}
```

quickcheck prints the seed on failure. Re-run with `QUICKCHECK_SEED=<seed>`.

### arbitrary

The `arbitrary` crate (used by `libfuzzer-sys` and `wasm-bindgen-test`) derives
`Arbitrary` via `#[derive(Arbitrary)]`. Constrain with custom `arbitrary_with`:

```rust
fn arb_even() -> impl Strategy<Value = i32> {
    any::<i32>().prop_map(|n| n * 2)
}
```

---

## Go / rapid and gopter

### rapid / `pgregory.net/rapid`

```go
import "pgregory.net/rapid"

func TestEven(t *testing.T) {
    rapid.Check(t, func(t *rapid.T) {
        n := rapid.IntRange(0, 1000).Draw(t, "n").(int) * 2
        if n%2 != 0 {
            t.Fatalf("not even: %d", n)
        }
    })
}
```

### Constrain without filter

rapid has no `filter`. Use `IntRange`, `IntMin`, `IntMax`, `SliceOfN`, and
custom generators via `Custom[ T]`:

```go
// Good: bounded range
rapid.IntRange(1, 100)

// Good: composite via Map
rapid.Map(rapid.IntRange(0, 500), func(n int) int { return n * 2 })
```

### Statistics

rapid does not report a reject counter. Emit a `FALSIFY_STATS` line:

```go
fmt.Println(`FALSIFY_STATS {"examples_run": 200, "examples_rejected": 0}`)
```

### Example count and seed

```bash
go test -run TestEven -rapid.tests=500 -rapid.seed=12345
```

### Regression corpus

rapid saves failures to `testdata/rapid/<test-name>.failfile`:

```bash
go test -run TestEven -rapid.failfile=testdata/rapid/TestEven.failfile
```

### Reproduce a recorded failure

```bash
go test -run TestEven -rapid.failfile=testdata/rapid/TestEven.failfile
```

### gopter

gopter uses generators (`gen.IntRange`, `gen.SliceOfN`) and has no native
filter. Statistics are not reported; use the `FALSIFY_STATS` escape hatch.

---

## Java / jqwik

### Custom generator

```java
@Property
void evenNumbers(@ForAll("even") int n) {
    Assertions.assertTrue(n % 2 == 0);
}

@Provide
Arbitrary<Integer> even() {
    return Arbitraries.integers().between(0, 1000).map(n -> n * 2);
}
```

### Constrain without filter

```java
// Bad
Arbitraries.integers().filter(n -> n >= 0)

// Good
Arbitraries.integers().between(0, Integer.MAX_VALUE)
```

For composite types, `Arbitraries.forType()` or `Combinators.combine`:

```java
Arbitrary<Pair> pairs = Combinators.combine(
    Arbitraries.integers(),
    Arbitraries.integers()
).as((a, b) -> a <= b ? new Pair(a, b) : new Pair(b, a));
```

### Statistics

jqwik reports a table on failure:

```
tries = 200, checks = 198
```

`tries` is generated examples, `checks` is those that reached the assertion.
`tries - checks` is the reject count. Use `@StatisticsReport` and
`Statistics.label()`:

```java
@Property
void test(@ForAll int n) {
    Statistics.label("sign").collect(n > 0 ? "positive" : "non-positive");
    ...
}
```

### Example count and seed

```java
@Property(samples = 500)
void test(...) { ... }
```

Seed: jqwik prints `seed = -1234567890` on failure. Re-run with:

```bash
mvn test -Djqwik.seeds=-1234567890
```

### Regression corpus

jqwik stores generated values in `.jqwik-database/`. On failure it prints the
seed; replay uses the same seed.

### Reproduce a recorded failure

```bash
mvn test -Djqwik.seeds=<seed>
```

---

## Generator smells

A property is only as good as its generator. These smells produce vacuous or
shallow properties that the non-vacuity check will catch, but knowing them
upstream saves regeneration attempts.

| Smell | Symptom | Fix |
|-------|---------|-----|
| Unbounded recursion depth | Stack overflow on deeply nested input | Cap depth with `st.recursive(..., max_leaves=N)` or equivalent |
| Only small values | Generator never emits large inputs; bugs at scale are missed | Mix in a high-value generator: `st.one_of(st.integers(0, 100), st.integers(10**6, 10**9))` |
| Compounding filter chain | Rejection rate compounds across chained filters | Construct by transformation; never chain more than one filter |
| Fixed-list sampling | Generator draws from a list of 5 constants; the property tests 5 inputs forever | Use a range or composite strategy, not `st.sampled_from` |
| Missing float edge cases | NaN, inf, -0.0 never appear | `st.floats(allow_nan=True, allow_infinity=True, allow_subnormal=True)` |
| Missing string edge cases | Empty string, surrogates, combining characters, null bytes never appear | `st.text(alphabet=st.characters(min_codepoint=0, max_codepoint=0x10FFFF))` |
| Size-coupled generation | Two collections generated independently never have the required size relationship | Generate the size once, then flatmap both collections from it |
