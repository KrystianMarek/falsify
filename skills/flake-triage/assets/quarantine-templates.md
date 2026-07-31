<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Non-silencing quarantine templates

Each ecosystem has a copy-pasteable annotation that keeps the test executing in
a non-gating lane, an owner, an expiry date, the matching CI change, and the
expiry-enforcement check. Each is contrasted against the silencing anti-pattern
it replaces.

A non-silencing quarantine satisfies all of:

- the test still runs on every CI invocation;
- a failure in the quarantined lane does not fail the build;
- the annotation carries an owner and an expiry date;
- the expiry date is enforced: a quarantine past its date fails the build.

---

## Python (pytest)

### Annotation

```python
import pytest

@pytest.mark.quarantine(
    owner="@alice",
    expires="2026-09-01",
    issue="FAL-42",
)
def test_flaky_feature():
    ...
```

Register the marker in `conftest.py`:

```python
def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "quarantine(owner, expires, issue): runs in a non-gating lane; "
        "must be renewed or removed before the expiry date",
    )
```

### CI change (GitHub Actions)

```yaml
  gating-tests:
    runs-on: ubuntu-latest
    steps:
      - run: pytest -m "not quarantine" --maxfail=1

  quarantined-tests:
    runs-on: ubuntu-latest
    continue-on-error: true
    steps:
      - run: pytest -m "quarantine"
      - name: Check quarantine expiry
        run: |
          python3 scripts/check_quarantine_expiry.py tests/
```

The gating job deselects quarantined tests. The quarantine job runs them with
`continue-on-error: true`, so a failure is visible but does not gate. The
expiry check reads every `@pytest.mark.quarantine` annotation and fails the
build if any `expires` date is in the past.

### Silencing anti-pattern

```python
@pytest.mark.skip(reason="flaky")
def test_flaky_feature():
    ...
```

The test never runs. A future fix to the root cause is invisible because the
test is not executing. No expiry, no owner.

---

## Go

### Annotation

```go
func TestFlakyFeature(t *testing.T) {
    quarantine.Test(t,
        quarantine.Owner("alice"),
        quarantine.Expires("2026-09-01"),
        quarantine.Issue("FAL-42"),
    )
    // test body
}
```

`quarantine.Test` is a small helper that calls `t.Parallel()` and registers
metadata. It does not skip the test.

### CI change (GitHub Actions)

```yaml
  gating-tests:
    runs-on: ubuntu-latest
    steps:
      - run: go test -count=1 -run '^Test[^Q]' ./...   # exclude quarantined

  quarantined-tests:
    runs-on: ubuntu-latest
    continue-on-error: true
    steps:
      - run: go test -count=1 -run 'Quarantine' ./...
      - name: Check quarantine expiry
        run: go run scripts/check_quarantine_expiry.go
```

### Silencing anti-pattern

```go
func TestFlakyFeature(t *testing.T) {
    t.Skip("flaky")
}
```

---

## Rust

### Annotation

```rust
#[cfg_attr(not(feature = "quarantine"), ignore = "quarantined owner=alice expires=2026-09-01 issue=FAL-42")]
#[test]
fn test_flaky_feature() {
    // test body
}
```

The test is ignored by default. When the `quarantine` feature is enabled, it
runs.

### CI change (GitHub Actions)

```yaml
  gating-tests:
    runs-on: ubuntu-latest
    steps:
      - run: cargo nextest run

  quarantined-tests:
    runs-on: ubuntu-latest
    continue-on-error: true
    steps:
      - run: cargo nextest run --features quarantine
      - name: Check quarantine expiry
        run: cargo run --bin check_quarantine_expiry
```

### Silencing anti-pattern

```rust
#[test]
#[ignore = "flaky"]
fn test_flaky_feature() {
    // never runs under any feature
}
```

The difference: the non-silencing annotation runs under a feature flag; the
silencing one never runs at all.

---

## Jest (TypeScript / JavaScript)

### Annotation

```typescript
describe.quarantine("flaky feature", {
  owner: "alice",
  expires: "2026-09-01",
  issue: "FAL-42",
}, () => {
  it("does the thing", () => {
    // test body
  });
});
```

`describe.quarantine` is a custom wrapper that tags the block. The tests run
but are reported in a separate lane.

### CI change (GitHub Actions)

```yaml
  gating-tests:
    runs-on: ubuntu-latest
    steps:
      - run: npx jest --testPathIgnorePatterns quarantine

  quarantined-tests:
    runs-on: ubuntu-latest
    continue-on-error: true
    steps:
      - run: npx jest --testPathPattern quarantine
      - name: Check quarantine expiry
        run: node scripts/check_quarantine_expiry.js
```

### Silencing anti-pattern

```typescript
describe.skip("flaky feature", () => {
  it("does the thing", () => { ... });
});
```

---

## Vitest (TypeScript / JavaScript)

### Annotation

```typescript
test("flaky feature", {
  meta: {
    quarantine: { owner: "alice", expires: "2026-09-01", issue: "FAL-42" },
  },
}, async () => {
  // test body
});
```

### CI change (GitHub Actions)

```yaml
  gating-tests:
    runs-on: ubuntu-latest
    steps:
      - run: npx vitest run --exclude "**/*quarantine*"

  quarantined-tests:
    runs-on: ubuntu-latest
    continue-on-error: true
    steps:
      - run: npx vitest run --include "**/*quarantine*"
      - name: Check quarantine expiry
        run: node scripts/check_quarantine_expiry.js
```

### Silencing anti-pattern

```typescript
test.skip("flaky feature", async () => { ... });
```

---

## Java (JUnit 5 / Maven Surefire)

### Annotation

```java
@Tag("quarantine")
@QuarantineOwner("alice")
@QuarantineExpires("2026-09-01")
@QuarantineIssue("FAL-42")
@Test
void flakyFeature() {
    // test body
}
```

### CI change (GitHub Actions)

```yaml
  gating-tests:
    runs-on: ubuntu-latest
    steps:
      - run: mvn test -Dgroups='!quarantine'

  quarantined-tests:
    runs-on: ubuntu-latest
    continue-on-error: true
    steps:
      - run: mvn test -Dgroups=quarantine
      - name: Check quarantine expiry
        run: java -cp target/classes CheckQuarantineExpiry
```

### Silencing anti-pattern

```java
@Disabled("flaky")
@Test
void flakyFeature() { ... }
```

---

## Expiry enforcement

Every template above includes an expiry-enforcement step. The check is simple:
read each quarantine annotation, parse the `expires` date, and fail the build
if any date is in the past. A quarantine that outlives its expiry is a
liability: either the root cause was fixed and the quarantine should be
removed, or it was not and the test should be investigated again. A permanent
quarantine is how a flaky test becomes an invisible missing test.

The enforcement script should live in the repository, not in this skill, so it
runs on every CI invocation. The skill emits the CI step that calls it; the
team owns the script.
