<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Harness patterns by language

One harness per entry point. Keep each harness under ~60 lines. A harness that
needs more than that is usually covering too much surface and should be split.

---

## Go (native `go test -fuzz`)

Go has the simplest path: no external tool, no separate build step, built into
the standard test runner.

```go
func FuzzAnsiDecode(f *testing.F) {
    f.Add([]byte("\x1b[31mhello\x1b[0m"))
    f.Add([]byte("\x1b[?25h"))
    f.Fuzz(func(t *testing.T, data []byte) {
        // Consume the whole input; derive everything from data.
        screen := NewScreen()
        screen.Write(data)

        // Round-trip invariant: re-encoding the visible cells
        // produces a subset of the input bytes.
        encoded := screen.Encode()
        if !bytes.Equal(encoded, stripControl(data)) {
            t.Errorf("round-trip mismatch")
        }
    })
}
```

Rules:
- `f.Add(...)` seeds are committed and run on every PR as regression cases.
- The fuzzer only explores during `go test -fuzz=FuzzAnsiDecode -fuzztime=...`.
  A plain `go test` runs only the seeds, which is exactly the PR-mode behavior.
- Every crash artifact lands in `testdata/fuzz/FuzzAnsiDecode/` and is
  auto-committed by `go test -fuzz`. **Do not gitignore these** -- they are the
  regression suite.
- Run with `-race` in nightly mode. Data races in a parser are real bugs.
- Avoid `time.Sleep` and `os.Getenv` in the harness body.

---

## Python (Atheris / libFuzzer)

Atheris is the standard Python fuzzing engine; it provides coverage-guided
mutation via libFuzzer's instrumentation.

```python
import atheris
import sys

def TestOneInput(data: bytes) -> None:
    try:
        parse_frame(data)
    except FrameError:
        return  # expected: malformed input raises a declared error
    # No blanket except -- an unexpected exception is a finding.

atheris.Setup(sys.argv, TestOneInput)
atheris.Fuzz()
```

Rules:
- Install with `pip install atheris` (requires clang on Linux).
- Atheris does not support macOS for the instrumentation engine. Run in CI on
  Linux only, or use `atheris.NoCoverage` locally for structural testing.
- Seed corpus via `-atheris_runs=0` then `atheris.Fuzz()` with a corpus
  directory argument. See `scripts/corpus_seed.py` for seeding.
- For pure-Python parsers, consider `hypothesis` with `st.binary()` as a
  complement, but it is not coverage-guided and is not a replacement.

---

## Rust (cargo-fuzz / libFuzzer)

```rust
#![no_main]

use libfuzzer_sys::fuzz_target;

fuzz_target!(|data: &[u8]| {
    if data.len() > 65536 {
        return; // bound allocation
    }
    if let Ok(decoded) = my_parser::decode(data) {
        // Round-trip invariant
        let re_encoded = my_parser::encode(&decoded);
        assert_eq!(re_encoded.as_slice(), data);
    }
    // Errors are expected; only panics and assertion failures are findings.
});
```

Rules:
- `cargo add cargo-fuzz` as a dev-dependency; `cargo fuzz add <target>`.
- Crashes are saved in `fuzz/artifacts/<target>/`. Commit them.
- Use `cargo fuzz run <target> -- -max_len=65536 -timeout=10` in nightly mode.
- For differential fuzzing against a reference implementation, assert
  equality inside the harness rather than just absence of panic.

---

## C/C++ (libFuzzer directly)

```c
#include <stdint.h>
#include <stddef.h>
#include "parser.h"

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size) {
    if (size > 65536) return 0;  // bound

    Parser *p = parser_new();
    parser_feed(p, data, size);
    parser_free(p);

    return 0;
}
```

Build: `clang -g -O1 -fsanitize=fuzzer,address -o fuzz_parser fuzz_parser.c parser.c`

Rules:
- Always build with `-fsanitize=address` (or `-fsanitize=undefined` for a
  second target). A fuzz target without a sanitizer finds almost nothing.
- Separate ASan and UBSan into two targets; combining them is slower and
  produces harder-to-triage reports.

---

## Differential fuzzing (any language pair)

When the same format is implemented in two languages (e.g. Python and Go both
implement an ANSI decoder), fuzz one and assert the other agrees:

```
Go harness:
    f.Fuzz(func(t *testing.T, data []byte) {
        go_result := go_ansi_decode(data)
        py_result := py_ansi_decode_via_cgo(data)  // or via subprocess
        if !bytes.Equal(go_result, py_result) {
            t.Errorf("differential mismatch:\n  go: %x\n  py: %x", go_result, py_result)
        }
    })
```

Prefer calling the second implementation in-process (cgo, FFI, a shared library)
over spawning a subprocess per input. Subprocess-per-input is 1000x slower and
will not explore meaningfully.

If cross-language in-process calls are infeasible, use a **golden differential**:
run the Python reference over a fixed corpus, commit the outputs, and have the
Go fuzzer assert agreement against the committed goldens. This is not
coverage-guided on the Python side, but it catches parser divergence on the
fuzzed inputs, which is the parity property that matters.

---

## Cross-cutting harness rules

- **Name the target for the entry point**, not for the format. `FuzzAnsiDecode`
  not `FuzzTerminal`.
- **One assertion per harness** unless doing differential or round-trip
  testing. Multiple unrelated assertions make triage harder.
- **Never catch `Exception` / `panic` / `error`** unless it is the parser's own
  declared error type and you re-raise anything else.
- **Log the input length, not the input**, on failure. Fuzzers already save the
  artifact; logging 64 KB of binary to stdout makes logs useless.
- **Keep the harness deterministic.** No `time.Now()`, no `rand.Intn()` without
  a seed derived from the fuzz input, no network, no file I/O.
