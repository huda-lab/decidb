"""Phase 2 forwarder for ``solver.types``: Phase 3 rewrites its importers and deletes it.

This module object *is* ``testkit.oracle.model``, so ``SolverStatus`` and the other enums keep one identity
whichever path imported them (enum members are compared by identity).
"""

from __future__ import annotations

import sys

from testkit.oracle import model

sys.modules[__name__] = model
