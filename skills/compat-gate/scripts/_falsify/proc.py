#
# SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
"""Subprocess execution with uniform logging and timeout handling.

Every falsify script routes its command execution through :func:`run` so that
verdicts are reproducible from the stderr transcript alone.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import time

TIMEOUT_EXIT = 124


def run(
    command: str,
    *,
    use_shell: bool = False,
    cwd: str | None = None,
    timeout: int | None = None,
    env: dict[str, str] | None = None,
) -> tuple[int, str]:
    """Run ``command`` and return ``(exit_code, combined_output)``.

    Returns ``(124, message)`` on timeout, matching the shell convention, so a
    timed-out command is never mistaken for a clean non-zero exit.
    """
    argv: str | list[str] = command if use_shell else shlex.split(command)
    merged: dict[str, str] | None = None
    if env is not None:
        merged = {**os.environ, **env}

    started = time.monotonic()
    try:
        completed = subprocess.run(  # noqa: S603
            argv,
            shell=use_shell,  # noqa: S602
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd,
            env=merged,
            check=False,
        )
    except subprocess.TimeoutExpired:
        elapsed = time.monotonic() - started
        print(f"  [{TIMEOUT_EXIT}] {elapsed:6.1f}s  {command}", file=sys.stderr)
        return TIMEOUT_EXIT, f"command exceeded {timeout}s: {command}"
    except FileNotFoundError as exc:
        print(f"  [127] {0.0:6.1f}s  {command}", file=sys.stderr)
        return 127, f"executable not found: {exc}"

    elapsed = time.monotonic() - started
    print(f"  [{completed.returncode}] {elapsed:6.1f}s  {command}", file=sys.stderr)
    return completed.returncode, (completed.stdout or "") + (completed.stderr or "")


def excerpt(text: str, limit: int = 400) -> str:
    """Truncate command output for embedding in a JSON verdict."""
    collapsed = text.strip()
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[:limit] + f"... [{len(collapsed) - limit} more characters]"
