#
# SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
"""Repeated execution, the shared non-flakiness primitive.

A single green run proves nothing about a generated test. This module runs a
command a fixed number of times and, when the suite supports it, once more
under a different random order or seed.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .proc import run


@dataclass
class RerunResult:
    ok: bool
    exits: list[int] = field(default_factory=list)
    runs: int = 0
    detail: str = ""
    outputs: list[str] = field(default_factory=list)

    @property
    def passes(self) -> int:
        return sum(1 for code in self.exits if code == 0)

    @property
    def fails(self) -> int:
        return sum(1 for code in self.exits if code != 0)


def rerun(
    command: str,
    *,
    repeats: int = 3,
    reseed_arg: str | None = None,
    use_shell: bool = False,
    cwd: str | None = None,
    timeout: int | None = None,
    expect: str = "pass",
    capture: bool = False,
) -> RerunResult:
    """Run ``command`` ``repeats`` times, plus one reseeded run when supplied.

    ``expect`` is ``"pass"`` (every run must exit 0), ``"fail"`` (every run must
    exit non-zero), or ``"any"`` (no expectation, used when the caller only
    wants the observed distribution, as flake detection does).
    """
    if expect not in {"pass", "fail", "any"}:
        raise ValueError(f"expect must be pass, fail or any, got {expect!r}")

    exits: list[int] = []
    outputs: list[str] = []

    commands = [command] * max(1, repeats)
    if reseed_arg is not None:
        commands.append(f"{command} {reseed_arg}".strip())

    for cmd in commands:
        code, text = run(cmd, use_shell=use_shell, cwd=cwd, timeout=timeout)
        exits.append(code)
        if capture:
            outputs.append(text)

    if expect == "pass":
        ok = all(code == 0 for code in exits)
    elif expect == "fail":
        ok = all(code != 0 for code in exits)
    else:
        ok = True

    reseeded = " (last run reseeded)" if reseed_arg else ""
    detail = f"{len(exits)} runs, exits {exits}, expect={expect}{reseeded}"
    return RerunResult(ok=ok, exits=exits, runs=len(exits), detail=detail, outputs=outputs)
