"""Phase 2 forwarder for ``tests._anr_oracle``: Phase 3 rewrites its importers and deletes it.

This module object *is* ``testkit.oracle.language``, the reference evaluator of the language, so every name, a
private one included, keeps one identity whichever path imported it, and ``from . import _anr_oracle`` gets that
module.
"""

from __future__ import annotations

import sys

from testkit.oracle import language

sys.modules[__name__] = language
