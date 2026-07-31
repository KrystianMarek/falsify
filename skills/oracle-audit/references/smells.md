<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Vacuous-test detectors

Each detector states what to look for, how to confirm it, a canonical example in
a named language, and the usual fix. Confirm every hit by reading the file;
`scripts/vacuity.py scan` is heuristic, and everything it reports for TypeScript,
JavaScript, Go, Java, Kotlin and C# carries `"confidence": "heuristic"`.

Severity is the detector's default. `critical` and `high` mean the test cannot
fail, or can only fail for reasons unrelated to the system under test. `medium`
and `low` mean the test can fail but its oracle is weak or its diagnosis is poor.

| Detector | Severity | Python | Heuristic languages |
|----------|----------|--------|---------------------|
| V1 zero assertions | critical | yes | yes |
| V2 tautological assertion | critical | yes | yes |
| V3 mock-call assertion only | high | yes | yes |
| V4 swallowed assertion | critical | yes | yes |
| V5 unasserted exception expectation | high | yes | yes |
| V6 snapshot-only test | high | yes | yes |
| V7 self-constructed literal assertion | high | yes | no |
| V8 freshly-constructed non-null | medium | yes | no |
| V9 unlinked skip or xfail | medium | yes | yes |
| V10 print-only test | critical | yes | yes |
| V11 assertion only inside a conditional | high | yes | no |
| V12 assertion roulette | low | yes | no |
| V13 eager test | low | yes | no |
| V14 mystery guest | medium | yes | no |
| V15 log-output-only assertion | medium | yes | no |
| V16 tautology through a mock | high | yes | no |

---

## V1. Zero assertions

**Look for** a test body with no `assert`, no `assertX` call, no `expect(...)`,
no `raises`/`assertThrows` context, and no mock verification.

**Confirm** by reading the whole body, including helper calls. A test that
delegates its assertions to a shared helper is not V1; resolve the helper first.
A test whose only purpose is "this does not raise" is V1 unless it documents
that intent, in which case make the intent an assertion.

**Canonical example** (Python).

```python
def test_notify_smoke():
    sink = Mock()
    notify(sink, "hello")
```

Anything at all can change in `notify` short of raising, and this passes.

**Fix.** Assert the return value, the observable state change, or, if the only
contract really is "does not raise", say so explicitly with a comment and an
assertion on the return value.

---

## V2. Tautological assertion

**Look for** `assert True`, `assert 1`, `assertTrue(true)`,
`expect(true).toBe(true)`, `assert.Equal(t, want, want)`, `assertEquals(x, x)`,
and any comparison whose two sides are the same source text.

**Confirm** by reading the compared expressions. `assert cfg == cfg` after a
round-trip through serialisation is still V2 if both sides name the same object;
it becomes a real test only when one side is the round-tripped copy.

**Canonical example** (TypeScript).

```ts
it("parses the header", () => {
  const parsed = parseHeader(raw);
  expect(true).toBe(true);
});
```

**Fix.** Assert on `parsed`. If the developer could not decide what to assert,
that is a specification gap; report it rather than inventing an assertion.

---

## V3. Mock-call assertion only

**Look for** a test whose only assertions are `assert_called_once()`,
`assert_called_with(...)`, `toHaveBeenCalled()`, `verify(mock).method()`, or
`AssertExpectations(t)`, with nothing asserted about the return value or the
state of the system under test.

**Confirm** that no assertion inspects a value produced by the code under test.
Interaction assertions are legitimate when the interaction *is* the contract, for
example "the retry policy calls the transport exactly three times". They are
vacuous when they restate the call the test itself made.

**Canonical example** (Python).

```python
def test_notify_calls_the_sink():
    sink = Mock()
    notify(sink, "hello")
    sink.assert_called_once()
```

The mutation `sink(message)` -> `sink(message); sink(message)` is killed. Every
other mutation in `notify`, including deleting its return value, survives.

**Fix.** Add an assertion on the observable outcome, and keep the interaction
assertion only when call count or call ordering is part of the specification.

---

## V4. Swallowed assertion

**Look for** `try: ... except: pass`, `except Exception: pass`,
`catch (e) {}`, `catch {}`, and `defer func() { recover() }()` wrapping a body
that contains an assertion.

**Confirm** that the assertion really sits inside the guarded block. An
`AssertionError` raised inside the `try` is caught by a bare `except`, so the
test passes exactly when the assertion fails.

**Canonical example** (Python).

```python
def test_config_roundtrip():
    try:
        assert load(dump(config)) == config
    except Exception:
        pass
```

**Fix.** Delete the handler. If a specific exception is genuinely expected, use
`pytest.raises` and assert on the exception.

---

## V5. Unasserted exception expectation

**Look for** a `pytest.raises` / `assertRaises` / `assertThrows` /
`expect(...).toThrow()` context whose body never calls the system under test, or
whose bound exception variable is never inspected when the test's stated purpose
is the exception's content.

**Confirm** by reading the block body. `with pytest.raises(ValueError): parse(x)`
is a real assertion. `with pytest.raises(ValueError): pass` is not, and neither
is `assertThrows(Exception.class, () -> {})`.

**Canonical example** (Java).

```java
@Test
void rejectsNegativeAmounts() {
    assertThrows(IllegalArgumentException.class, () -> {});
}
```

**Fix.** Put the call inside the block, and assert on the message or error code
when the test name claims a specific failure mode.

---

## V6. Snapshot-only test

**Look for** `toMatchSnapshot()`, `toMatchInlineSnapshot()`, syrupy's
`assert result == snapshot`, `cupaloy.SnapshotT`, and approval tests as the only
assertion in the test.

**Confirm** whether the snapshot was reviewed or accepted wholesale. A snapshot
regenerated by `--update-snapshots` after every failure is a record of current
behaviour, not a statement of intended behaviour, and it cannot fail on a change
the author accepted without reading.

**Canonical example** (TypeScript).

```ts
it("renders the invoice", () => {
  expect(render(invoice)).toMatchSnapshot();
});
```

**Fix.** Keep the snapshot for layout breadth, and add explicit assertions for
the two or three fields the test's name claims to be about.

---

## V7. Self-constructed literal assertion

**Look for** an assertion whose two sides are both literals, or both names bound
in the test to literal expressions, with no call to the code under test in
between.

**Confirm** by tracing each side back to its binding. This is the test that
survives a total deletion of the module it claims to test.

**Canonical example** (Python).

```python
def test_default_timeout():
    expected = 30
    actual = 30
    assert actual == expected
```

**Fix.** Read one side from the code under test: `assert Config().timeout == 30`.

---

## V8. Freshly-constructed non-null as sole assertion

**Look for** `assert obj is not None`, `assertNotNull(obj)`,
`expect(obj).toBeDefined()` as a test's only assertion, where `obj` was
constructed inside the test.

**Confirm** that the constructor can, in principle, return `None`. In most
languages it cannot, so the assertion is unfalsifiable by construction.

**Canonical example** (Java).

```java
@Test
void createsClient() {
    HttpClient client = new HttpClient(config);
    assertNotNull(client);
}
```

**Fix.** Assert a property the constructor is contracted to establish, such as
`client.timeout()` or the parsed base URL.

---

## V9. Unlinked skip or xfail

**Look for** `@pytest.mark.skip`, `@pytest.mark.xfail`, `@unittest.skip`,
`it.skip`, `test.todo`, `xit`, `t.Skip()`, `@Disabled`, `@Ignore`, with no ticket
reference in the reason.

**Confirm** by searching the reason string for a ticket key, an issue number, or
a URL. A skip with a linked, open ticket is a scheduled repair. A skip with the
reason `"flaky"` is a permanent hole nobody owns.

**Canonical example** (Go).

```go
func TestReconnectAfterTimeout(t *testing.T) {
    t.Skip("flaky on CI")
}
```

**Fix.** Attach a ticket and an owner, or delete the test. Note that `xfail`
without `strict=True` also passes when the test unexpectedly starts working, so
it cannot detect the fix it is waiting for.

---

## V10. Print-only test

**Look for** a test with no assertions whose only observable effect is
`print`, `console.log`, `fmt.Println`, or `System.out.println`.

**Confirm** that the output is not captured and asserted elsewhere. Almost
always it is not; the developer was debugging and the debugging survived.

**Canonical example** (Python).

```python
def test_parse():
    print(parse("2026-01-01"))
```

**Fix.** Turn the printed expression into an assertion. The value the developer
was inspecting is the value the test should pin.

---

## V11. Assertion only inside a conditional

**Look for** tests whose every assertion is nested inside an `if`, a `for`, a
`while`, or an `except` clause, with none at the top level of the body.

**Confirm** by evaluating the guard. `for item in results: assert item.ok` is
vacuous when `results` is empty, which is exactly the failure mode a broken
query produces. `if platform.system() == "Linux": assert ...` is vacuous on every
other runner in the matrix.

**Canonical example** (Python).

```python
def test_all_records_are_valid():
    for record in fetch_records():
        assert record.is_valid()
```

**Fix.** Assert the collection is non-empty first, then assert over it. For
platform guards, either skip explicitly with a reason or provide the other arm.
This is the test-level form of the empty-selection gate in
`test-gate-audit/references/detectors.md` D4.

---

## V12. Assertion roulette

**Look for** four or more unlabelled assertions in one test.

**Confirm** by asking what the failure output tells a reader. Assertion roulette
does not make a test unfalsifiable; it makes the failure undiagnosable, which
makes the test likely to be skipped or weakened the first time it goes red.

**Canonical example** (Python).

```python
def test_response():
    assert response.status == 200
    assert response.headers["content-type"] == "application/json"
    assert response.body["id"] == 7
    assert response.body["state"] == "ready"
```

**Fix.** Split by concern, or parametrise, or add messages. Reported at `low`
because it is a maintainability defect, not a vacuity defect.

**Evidence.** arXiv:2410.10628 measures Assertion Roulette, Eager Test and
Duplicate Assert at elevated rates in LLM-generated unit tests.

---

## V13. Eager test

**Look for** one test exercising five or more distinct callables of the system
under test with three or more assertions.

**Confirm** by naming what the test verifies. If the answer needs the word "and"
more than once, it is eager. An eager test that fails names a workflow, not a
defect, and its first failing assertion hides every later one.

**Canonical example** (Python).

```python
def test_user_lifecycle():
    user = create_user(...)
    assert user.id
    login(user)
    update_profile(user, ...)
    assert user.profile.name == "x"
    deactivate(user)
    assert not user.active
```

**Fix.** Split into one test per contract, and keep at most one integration test
covering the sequencing itself.

---

## V14. Mystery guest

**Look for** tests that read a file by absolute path, hit the network, use a
shared database, read `os.environ`, or shell out, without a fixture that owns
the resource.

**Confirm** by running the test on a clean machine with no network. A mystery
guest makes the test fail for reasons unrelated to the code under test, and the
usual repair is to weaken or skip it, which converts it into V9.

**Canonical example** (Python).

```python
def test_load_config():
    config = load(open("/etc/app/config.yaml"))
    assert config.region == "eu-west-1"
```

**Fix.** Use `tmp_path`, a fixture, or an in-process fake. Keep the real
dependency in a separately tagged integration suite.

---

## V15. Log-output-only assertion

**Look for** tests whose assertions reference only `caplog`, `capsys`, captured
stdout, or a log-record list.

**Confirm** whether the log line is part of the contract. Occasionally it is, for
audit logging. Usually the log line is incidental, so the test pins a message
string while the behaviour it accompanies is unverified, and it breaks on every
harmless wording change.

**Canonical example** (Python).

```python
def test_retry_logs():
    with caplog.at_level(logging.WARNING):
        client.fetch()
    assert "retrying" in caplog.text
```

**Fix.** Assert the retry count or the eventual result. Keep the log assertion
only where the log is the specified output.

---

## V16. Tautology through a mock

**Look for** `mock.assert_called_once_with(X)` where every argument `X` is a
literal or a name the test itself bound and passed into the call under test.

**Confirm** by tracing the argument. If the test writes
`send(client, "payload")` and then asserts `client.send.assert_called_once_with("payload")`,
it has asserted that Python passes arguments. The only mutation it can kill is
one that drops or duplicates the call.

**Canonical example** (Python).

```python
def test_send_forwards_payload():
    client = Mock()
    send(client, "payload")
    client.send.assert_called_once_with("payload")
```

**Fix.** Assert on a transformation the code under test performs: the encoded
body, the derived header, the computed retry deadline. If the code performs no
transformation, the wrapper may not be worth a unit test at all.
