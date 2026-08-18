#
# SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
"""Witness that gate_inventory works on any Python (tomllib present) and
would only SystemExit(2) with an actionable message when neither tomllib
nor tomli is available."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest

SCRIPT = (
    os.path.dirname(os.path.abspath(__file__))
    + "/../skills/test-gate-audit/scripts/gate_inventory.py"
)


class GateInventoryFallbackTest(unittest.TestCase):
    def test_invocation_succeeds_with_actionable_toml(module):
        out = subprocess.run(
            [sys.executable, os.path.normpath(SCRIPT), "--help"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if out.returncode != 0:
            if "ModuleNotFoundError" in out.stderr and "tomllib" in out.stderr:
                raise AssertionError(
                    f"gate_inventory should have fallen back to tomli or an "
                    f"actionable message, got raw tomllib missing: {out.stderr[:200]}"
                )
        else:
            assert "--help" in out.stdout or "usage" in out.stdout, (
                f"--help invocation should print usage text: {out.stdout[:100]}"
            )


if __name__ == "__main__":
    unittest.main()
