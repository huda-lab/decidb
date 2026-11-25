"""Phase 2 forwarder for ``tests._output_helpers``: Phase 3 rewrites its importers and deletes it.

This module object *is* ``testkit.harness.output``, which holds the leak guard (``assert_no_internal_leak``,
``INTERNAL_TAG_RE``, ``INTERNAL_ERROR_MARKERS``), so every name keeps one identity whichever path imported it.
"""

from __future__ import annotations

import sys

from testkit.harness import output

sys.modules[__name__] = output
