#!/usr/bin/env python3
#
# SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
"""The falsifiability probe: inject a fault, prove the artifact fails.

This is the core abstraction of the falsify suite. Every skill's headline
assurance reduces to it:

  mutation-harden         the kill-test must fail on the target mutant
  property-harden         the property must fail on an injected mutant
  oracle-audit            a test that survives every injected fault is vacuous
  differential-bootstrap  the harness must report a divergence under injection
  flake-triage            a deflaked test must still fail on the faults it caught
  compat-gate             the gate must fail on a synthetic breaking change
  regression-witness      the test must fail on the pre-fix tree

An artifact that passes under injection is not a gate. It is decoration.

Reversion is guaranteed. The original bytes are restored in a ``finally``
block, and an ``atexit`` backstop restores anything still outstanding when the
interpreter dies unexpectedly.
"""

from __future__ import annotations

import argparse
import atexit
import json
import os
import signal
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


if __package__ in (None, ""):  # invoked as a path, not as a module
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from _falsify.errors import EXIT_ERROR, EXIT_REJECTED, FalsifyError
    from _falsify.proc import excerpt, run
else:
    from .errors import EXIT_ERROR, EXIT_REJECTED, FalsifyError
    from .proc import excerpt, run

_OUTSTANDING: dict[Path, tuple[bytes, os.stat_result]] = {}

#: Monotonically advancing timestamp applied to every mutated file.
#:
#: Interpreters and build tools cache compiled output keyed on the source
#: (mtime, size) pair. Two injections of equal length applied within one
#: filesystem mtime tick are indistinguishable to that cache, so the second
#: probe can execute the first probe's bytecode and invert its own verdict.
#: Pushing mtime strictly forward on each write makes the pair unique;
#: restoring the original stat on revert leaves the tree untouched while
#: guaranteeing any cache populated during the probe is treated as stale.
_MTIME_CURSOR = [0.0]


def _bump_mtime(path: Path) -> None:
    _MTIME_CURSOR[0] = max(_MTIME_CURSOR[0] + 1.0, time.time() + 1.0)
    os.utime(path, (_MTIME_CURSOR[0], _MTIME_CURSOR[0]))


def _restore(path: Path, original: bytes, stat: os.stat_result) -> None:
    path.write_bytes(original)
    os.utime(path, (stat.st_atime, stat.st_mtime))


def _restore_all() -> None:
    for path, (original, stat) in list(_OUTSTANDING.items()):
        try:
            _restore(path, original, stat)
        except OSError:  # pragma: no cover - best effort during interpreter teardown
            print(f"probe: FAILED to restore {path}", file=sys.stderr)
        else:
            _OUTSTANDING.pop(path, None)


atexit.register(_restore_all)


def _on_signal(signum: int, _frame: Any) -> None:  # pragma: no cover - signal path
    _restore_all()
    raise SystemExit(128 + signum)


for _sig in (signal.SIGINT, signal.SIGTERM):
    try:
        signal.signal(_sig, _on_signal)
    except (ValueError, OSError):  # pragma: no cover - not on the main thread
        pass


@dataclass
class ProbeResult:
    ok: bool
    detail: str
    artifact_exit: int = -1
    injected: str = ""
    expect: str = "fail"
    output: str = ""
    reverted: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "detail": self.detail,
            "artifact_exit": self.artifact_exit,
            "injected": self.injected,
            "expect": self.expect,
            "reverted": self.reverted,
            "output": excerpt(self.output),
        }


@dataclass
class ProbeReport:
    results: list[ProbeResult] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.results) and all(r.ok for r in self.results)

    @property
    def blind_spots(self) -> list[str]:
        """Injections the artifact could not see. These are the real finding."""
        return [r.injected for r in self.results if not r.ok]

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "probes": len(self.results),
            "discriminated": sum(1 for r in self.results if r.ok),
            "blind_spots": self.blind_spots,
            "results": [r.as_dict() for r in self.results],
        }


def _judge(expect: str, exit_code: int) -> bool:
    if expect == "fail":
        return exit_code != 0
    if expect == "pass":
        return exit_code == 0
    raise ValueError(f"expect must be 'fail' or 'pass', got {expect!r}")


def _detail(expect: str, exit_code: int, ok: bool) -> str:
    wanted = "non-zero" if expect == "fail" else "zero"
    if ok:
        return f"artifact exited {exit_code} under injection, as required ({wanted})"
    if expect == "fail":
        return (
            f"artifact exited {exit_code} under injection; it did not detect the fault, "
            "so it is not discriminating"
        )
    return f"artifact exited {exit_code} under injection; it was expected to tolerate the change"


def probe_patch(
    *,
    target_file: str | Path,
    find: str,
    replace: str,
    artifact_cmd: str,
    expect: str = "fail",
    use_shell: bool = False,
    cwd: str | None = None,
    timeout: int | None = None,
    count: int = 1,
) -> ProbeResult:
    """Textually inject a fault into ``target_file`` and run ``artifact_cmd``.

    ``count`` bounds the number of replacements; ``0`` means replace every
    occurrence. The file is always restored, including on exception.
    """
    path = Path(target_file).resolve()
    if not path.is_file():
        raise FalsifyError(f"probe target is not a file: {path}")
    if find == replace:
        raise FalsifyError("probe injection is a no-op: find and replace are identical")

    original = path.read_bytes()
    original_stat = path.stat()
    try:
        text = original.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FalsifyError(f"probe target is not utf-8 text: {path}") from exc

    occurrences = text.count(find)
    if occurrences == 0:
        raise FalsifyError(f"probe pattern not found in {path}: {find!r}")

    mutated = text.replace(find, replace) if count == 0 else text.replace(find, replace, count)
    if mutated == text:
        raise FalsifyError(f"probe injection changed nothing in {path}")

    injected = f"{path.name}: {find!r} -> {replace!r}"
    _OUTSTANDING[path] = (original, original_stat)
    reverted = False
    try:
        path.write_text(mutated, encoding="utf-8")
        _bump_mtime(path)
        code, output = run(artifact_cmd, use_shell=use_shell, cwd=cwd, timeout=timeout)
    finally:
        _restore(path, original, original_stat)
        reverted = path.read_bytes() == original
        _OUTSTANDING.pop(path, None)

    ok = _judge(expect, code)
    return ProbeResult(
        ok=ok,
        detail=_detail(expect, code, ok),
        artifact_exit=code,
        injected=injected,
        expect=expect,
        output=output,
        reverted=reverted,
    )


def probe_cmd(
    *,
    inject_cmd: str,
    revert_cmd: str,
    artifact_cmd: str,
    expect: str = "fail",
    use_shell: bool = False,
    cwd: str | None = None,
    timeout: int | None = None,
) -> ProbeResult:
    """Inject via an arbitrary command, run the artifact, always revert.

    Used where the fault is not a text substitution: regenerating a schema,
    checking out a different revision of one file, renumbering a protobuf
    field, or removing a symbol through a refactoring tool.
    """
    inject_code, inject_out = run(inject_cmd, use_shell=use_shell, cwd=cwd, timeout=timeout)
    if inject_code != 0:
        run(revert_cmd, use_shell=use_shell, cwd=cwd, timeout=timeout)
        raise FalsifyError(
            f"injection command failed with exit {inject_code}: {inject_cmd}\n{excerpt(inject_out)}"
        )

    try:
        code, output = run(artifact_cmd, use_shell=use_shell, cwd=cwd, timeout=timeout)
    finally:
        revert_code, revert_out = run(revert_cmd, use_shell=use_shell, cwd=cwd, timeout=timeout)

    reverted = revert_code == 0
    ok = _judge(expect, code)
    detail = _detail(expect, code, ok)
    if not reverted:
        detail += f"; WARNING revert command exited {revert_code}: {excerpt(revert_out, 200)}"

    return ProbeResult(
        ok=ok,
        detail=detail,
        artifact_exit=code,
        injected=inject_cmd,
        expect=expect,
        output=output,
        reverted=reverted,
    )


def probe_many(
    *,
    target_file: str | Path,
    mutants: list[tuple[str, str]],
    artifact_cmd: str,
    expect: str = "fail",
    use_shell: bool = False,
    cwd: str | None = None,
    timeout: int | None = None,
) -> ProbeReport:
    """Run one probe per mutant and collect the blind spots.

    Every mutant is attempted even after one fails, because the set the
    artifact cannot see is more useful than the first miss.
    """
    if not mutants:
        raise FalsifyError(
            "no mutants supplied; a discrimination check with an empty mutant set "
            "would pass vacuously, which is the exact defect this suite exists to prevent"
        )
    report = ProbeReport()
    for find, replace in mutants:
        try:
            report.results.append(
                probe_patch(
                    target_file=target_file,
                    find=find,
                    replace=replace,
                    artifact_cmd=artifact_cmd,
                    expect=expect,
                    use_shell=use_shell,
                    cwd=cwd,
                    timeout=timeout,
                )
            )
        except FalsifyError as exc:
            report.results.append(
                ProbeResult(
                    ok=False,
                    detail=f"probe could not be applied: {exc}",
                    injected=f"{find!r} -> {replace!r}",
                    expect=expect,
                )
            )
    return report


def load_mutants(spec: str) -> list[tuple[str, str]]:
    """Parse a mutant specification.

    Accepts a JSON file path containing ``[{"find": ..., "replace": ...}, ...]``
    or a list of two-element arrays, or an inline ``find=>replace`` pair.
    """
    path = Path(spec)
    if path.is_file():
        payload = json.loads(path.read_text(encoding="utf-8"))
        mutants: list[tuple[str, str]] = []
        for entry in payload:
            if isinstance(entry, dict):
                mutants.append((entry["find"], entry["replace"]))
            else:
                mutants.append((entry[0], entry[1]))
        return mutants
    if "=>" in spec:
        find, _, replace = spec.partition("=>")
        return [(find, replace)]
    raise FalsifyError(f"cannot parse mutant specification: {spec!r}")


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="probe.py",
        description="Inject a fault and prove the artifact fails.",
    )
    parser.add_argument("--target-file", required=True)
    parser.add_argument(
        "--mutant",
        action="append",
        required=True,
        help="'find=>replace', or a path to a JSON mutant file. Repeatable.",
    )
    parser.add_argument("--artifact-cmd", required=True, help="Command whose failure proves discrimination.")
    parser.add_argument("--expect", choices=["fail", "pass"], default="fail")
    parser.add_argument("--shell", action="store_true")
    parser.add_argument("--cwd")
    parser.add_argument("--timeout", type=int, default=900)
    args = parser.parse_args(argv)

    try:
        mutants: list[tuple[str, str]] = []
        for spec in args.mutant:
            mutants.extend(load_mutants(spec))
        report = probe_many(
            target_file=args.target_file,
            mutants=mutants,
            artifact_cmd=args.artifact_cmd,
            expect=args.expect,
            use_shell=args.shell,
            cwd=args.cwd,
            timeout=args.timeout,
        )
    except FalsifyError as exc:
        print(f"probe error: {exc}", file=sys.stderr)
        return EXIT_ERROR

    print(json.dumps(report.as_dict(), indent=2, sort_keys=True))
    return 0 if report.ok else EXIT_REJECTED


if __name__ == "__main__":
    raise SystemExit(_main())
