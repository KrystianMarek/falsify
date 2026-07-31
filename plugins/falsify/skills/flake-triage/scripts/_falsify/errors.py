#
# SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
"""Error type shared by every falsify script."""

from __future__ import annotations


class FalsifyError(RuntimeError):
    """Raised when the environment or the inputs make a verdict impossible.

    This is distinct from a rejected verdict. A rejection is a real answer:
    the artifact failed the filter. A FalsifyError means no answer could be
    computed, and callers must exit 2 rather than reporting either outcome.
    """


EXIT_ACCEPTED = 0
EXIT_REJECTED = 1
EXIT_ERROR = 2
