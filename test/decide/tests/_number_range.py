"""Phase 2 forwarder for ``tests._number_range``: Phase 3 rewrites its importers and deletes it.

This module object *is* ``testkit.oracle.number_range``, the oracle of the number-range warning, so every name keeps
one identity whichever path imported it.
"""

from __future__ import annotations

import sys

from testkit.oracle import number_range

sys.modules[__name__] = number_range
