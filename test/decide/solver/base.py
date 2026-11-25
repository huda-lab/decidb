"""Phase 2 forwarder for ``solver.base``: Phase 3 rewrites its importers and deletes it.

This module object *is* ``testkit.oracle.recorder``, so ``OracleSolver`` keeps one identity whichever path imported it.
"""

from __future__ import annotations

import sys

from testkit.oracle import recorder

sys.modules[__name__] = recorder
