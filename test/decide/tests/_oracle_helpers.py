"""Phase 2 forwarder for ``tests._oracle_helpers``: Phase 3 rewrites its importers and deletes it.

This module object *is* ``testkit.oracle.encodings``, the shared MILP encodings of DECIDE constructs, so every name
keeps one identity whichever path imported it.
"""

from __future__ import annotations

import sys

from testkit.oracle import encodings

sys.modules[__name__] = encodings
