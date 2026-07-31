#
# SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
"""Verdict emission shared by every falsify script.

The contract every skill's script honours:

* stdout carries exactly one JSON object, the verdict;
* stderr carries human-readable progress;
* exit code 0 means accepted, 1 means rejected, 2 means no verdict possible.

A skill reports what the final run printed. It never reports from a projected
or remembered result.
"""

from __future__ import annotations

import json
import sys
from typing import Any

from .errors import EXIT_ACCEPTED, EXIT_REJECTED


def check(name: str, ok: bool, detail: str) -> dict[str, Any]:
    """Record one boolean assurance and log it."""
    print(f"  {'PASS' if ok else 'FAIL'}  {name}: {detail}", file=sys.stderr)
    return {"check": name, "ok": bool(ok), "detail": detail}


def emit(payload: dict[str, Any], checks: list[dict[str, Any]]) -> int:
    """Attach ``checks`` to ``payload``, print the verdict, return an exit code."""
    accepted = all(entry["ok"] for entry in checks) if checks else False
    payload["checks"] = checks
    payload["accepted"] = accepted
    payload["rejected_checks"] = [e["check"] for e in checks if not e["ok"]]
    print(json.dumps(payload, indent=2, sort_keys=True, default=str))
    return EXIT_ACCEPTED if accepted else EXIT_REJECTED
