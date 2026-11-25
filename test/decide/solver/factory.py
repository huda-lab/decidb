"""Phase 2 forwarder for ``solver.factory``: Phase 3 rewrites its importers and deletes it.

This module object *is* ``testkit.oracle.recorder``, which holds ``get_solver``.
"""

from __future__ import annotations

import sys

from testkit.oracle import recorder

sys.modules[__name__] = recorder
