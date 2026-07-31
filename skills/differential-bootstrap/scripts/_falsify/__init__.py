#
# SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
"""Shared deterministic-filter primitives for falsify skills.

This package is vendored into each skill at ``scripts/_falsify/`` so that an
installed skill directory is self-contained regardless of how it was
transported. The canonical source is ``skills/_shared/_falsify/``; run
``scripts/skillsctl.py vendor`` after changing it, and ``--check`` will fail
the build when a vendored copy drifts.

Standard library only. These modules run inside whatever toolchain the target
repository already has.
"""

from __future__ import annotations

__all__ = ["engines", "errors", "proc", "probe", "rerun", "verdict"]

VERSION = "1.0.0"
