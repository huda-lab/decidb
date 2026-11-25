"""Phase 2 forwarder for ``tests._brute_force``: Phase 3 rewrites its importers and deletes it.

This module object *is* ``testkit.oracle.brute_force``, so every name keeps one identity whichever path imported it.
"""

from __future__ import annotations

import sys

from testkit.oracle import brute_force

sys.modules[__name__] = brute_force
