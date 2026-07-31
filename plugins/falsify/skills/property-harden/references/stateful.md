<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Stateful property testing

Model-based testing is the highest-yield form of property testing and the
highest effort. It finds bugs that no single-input property can reach: bugs
that emerge only after a sequence of operations, bugs in state transitions,
bugs where the order of operations matters. It earns its cost when the system
has a state machine with invariants that should hold across every reachable
state, and when example-based tests have already missed sequence-dependent
defects.

---

## The model

The model is a simplified, obviously correct reference implementation. It
stands in for the system under test. After every command, the model and the
system should agree.

Choose a model that is simpler than the system, not one that is as complex. A
Python dict standing in for a cache. A list standing in for a bounded queue.
An integer standing in for a counter. The model is correct by construction
because it uses only primitives that are themselves trusted.

The failure mode: the model is as complex as the system. A bug in the model
then looks like a bug in the system, and the property reports false alarms that
erode trust. If you cannot write the model in 20 lines, the system is probably
too complex for this approach, or the model is the wrong abstraction.

---

## Frameworks

### Hypothesis: RuleBasedStateMachine

```python
from hypothesis.stateful import RuleBasedStateMachine, rule, invariant, initialize
from hypothesis import strategies as st

class CacheModel(RuleBasedStateMachine):
    def __init__(self):
        self.cache = {}
        self.model = {}

    @rule(key=st.text(), value=st.integers())
    def put(self, key, value):
        self.cache[key] = value
        self.model[key] = value

    @rule(key=st.text())
    def get(self, key):
        result = self.cache.get(key)
        assert result == self.model.get(key)

    @invariant()
    def sizes_match(self):
        assert len(self.cache) == len(self.model)

TestCacheModel = CacheModel.TestCase
```

**Preconditions.** Use `precondition` to keep sequences valid without filtering
inputs. A `precondition` on a rule skips the rule when the condition fails,
which is a controlled rejection, not a vacuous filter. The distinction:
`precondition` rejects the rule invocation, not the generated input. The
generator still produces valid values; the rule simply does not fire.

```python
from hypothesis.stateful import precondition

class BoundedQueueModel(RuleBasedStateMachine):
    def __init__(self):
        self.queue = []
        self.capacity = 3

    @rule(item=st.integers())
    @precondition(lambda self: len(self.queue) < self.capacity)
    def enqueue(self, item):
        self.queue.append(item)

    @rule()
    @precondition(lambda self: len(self.queue) > 0)
    def dequeue(self):
        self.queue.pop(0)
```

**Invariants.** Check after every command for tight detection. Check at the
end only for cheaper runs. The trade-off: after-every-command finds the exact
command that broke the invariant; end-only finds that it broke somewhere in the
sequence. Hypothesis shrinks to the minimal failing sequence in both cases.

### fast-check: fc.commands

```typescript
import fc from 'fast-check';

const commands = [
    fc.commands([
        fc.record({ key: fc.string(), value: fc.integer() }).map(({ key, value }) => ({
            run: (model) => {
                model.cache[key] = value;
                actualCache.set(key, value);
            },
            check: (model) => true,
        })),
    ]),
];

fc.assert(fc.asyncProperty(fc.commands(commands, { maxCommands: 100 }), (cmds) => {
    const setup = () => ({ model: { cache: {} }, real: () => new Cache() });
    fc.modelRun(setup, cmds);
}));
```

**Preconditions.** The `check` function on each command determines whether the
command can run. Return false to skip. This is fast-check's equivalent of
Hypothesis `precondition`.

### Rust: proptest-state-machine

```rust
use proptest::state_machine::{ReferenceStateMachine, StateMachineTest};

#[derive(Clone, Debug)]
enum CacheCommand {
    Put(String, i32),
    Get(String),
}

#[derive(Clone, Debug, Default)]
struct CacheModel {
    data: std::collections::HashMap<String, i32>,
}

impl ReferenceStateMachine for CacheModel {
    type State = Self;
    type Transition = CacheCommand;

    fn init_state() -> Self { Self::default() }

    fn transitions(state: &Self) -> Box<dyn Iterator<Item = CacheCommand>> {
        Box::new(vec![CacheCommand::Put("k".into(), 1)].into_iter())
    }

    fn apply(state: &mut Self, transition: &CacheCommand) {
        match transition {
            CacheCommand::Put(k, v) => { state.data.insert(k.clone(), *v); }
            _ => {}
        }
    }
}
```

**Preconditions.** `transitions` can inspect the current state and only emit
valid commands. This is construction, not filtering: the generator never
produces an invalid command.

### Go: rapid state machines

rapid does not have a first-class state-machine type. Build one with
`rapid.MakeDraw` and a loop:

```go
func TestCacheStateMachine(t *testing.T) {
    rapid.Check(t, func(t *rapid.T) {
        cache := NewCache()
        model := map[string]int{}
        for i := 0; i < 100; i++ {
            op := rapid.IntRange(0, 1).Draw(t, "op").(int)
            switch op {
            case 0:
                key := rapid.String().Draw(t, "key").(string)
                val := rapid.Int().Draw(t, "val").(int)
                cache.Put(key, val)
                model[key] = val
            case 1:
                key := rapid.String().Draw(t, "key").(string)
                if got := cache.Get(key); got != model[key] {
                    t.Fatalf("get %s: got %v, want %v", key, got, model[key])
                }
            }
            if cache.Len() != len(model) {
                t.Fatalf("size mismatch: cache=%d model=%d", cache.Len(), len(model))
            }
        }
    })
}
```

### Java: jqwik action chains

```java
@Property
void cacheActions(@ForAll("cacheActions") ActionChain<Cache> chain) {
    chain.run(new Cache());
}

@Provide
Arbitrary<Action<Cache>> cacheActions() {
    return Arbitraries.oneOf(
        Arbitraries.strings().map(key -> Action.just(cache -> {
            cache.put(key, 1);
            return true;
        })),
        Arbitraries.constant(Action.just(cache -> {
            assert cache.size() >= 0;
            return true;
        }))
    );
}
```

### RapidCheck (C++)

RapidCheck provides `rc::state::StateModel` and `rc::state::gen::applyOne`.
The pattern is the same: define a model, define commands as transitions
between model states, and assert the real state matches the model after each
command.

---

## Shrinking

The main payoff of stateful PBT is the minimised failing sequence. When a
property fails, the framework shrinks the command sequence to the shortest one
that reproduces the failure. A 100-command sequence that triggers a bug is
shrunk to 2 or 3 commands. That minimal sequence is the bug report.

Shrinking quality varies by framework. Hypothesis and fast-check have the most
mature shrinkers. proptest's state machine shrinking is improving but less
aggressive. rapid's shrinking on command loops is manual (the loop length is
shrunk, but command choices within the loop are not). Expect longer minimal
sequences from rapid and jqwik than from Hypothesis and fast-check.

---

## Preconditions vs vacuity

The line between a legitimate precondition and a vacuous filter is the same as
for single-input properties. A precondition that rejects 99% of commands is
vacuous: the property tests one command sequence, not the space of valid
sequences. Check the rejection rate with `property_assurance.py stats`.

The fix is the same: construct valid command sequences rather than filtering
them. If a `dequeue` requires a non-empty queue, precondition on
`len(self.queue) > 0` (the rule is skipped, no input is wasted), rather than
generating a dequeue and asserting it does not crash on an empty queue.

---

## When stateful PBT earns its cost

Stateful PBT is worth the effort when all of these hold:

1. The system has a state machine with invariants that should hold across
   every reachable state.
2. Example-based tests have already missed sequence-dependent defects, or the
   system is new and no example-based tests exist yet.
3. A model can be written in under 20 lines using trusted primitives.
4. The system's operations are deterministic and fast (under 10 ms each), so a
   100-command sequence runs in under 1 second.

If the system is non-deterministic, slow, or requires external state (a
database, a network), stateful PBT is not the right tool. The property will
find flaky failures that are impossible to reproduce, and the team will delete
it.
