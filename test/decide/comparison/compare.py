"""Phase 2 forwarder for ``comparison.compare``: Phase 3 rewrites its importers and deletes it.

This module object *is* ``testkit.judge.answer``, which holds ``compare_solutions``, so every name keeps one identity
whichever path imported it.
"""

from __future__ import annotations

import sys

from testkit.judge import answer

sys.modules[__name__] = answer
