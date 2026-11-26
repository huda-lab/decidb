"""Phase 2 forwarder for ``tests._diagnostic_invariants``: Phase 3 rewrites its importers and deletes it.

This module object *is* ``testkit.judge.invariants``, the invariants every DECIDE diagnosis must satisfy, so every
name keeps one identity whichever path imported it.
"""

from __future__ import annotations

import sys

from testkit.judge import invariants

sys.modules[__name__] = invariants
