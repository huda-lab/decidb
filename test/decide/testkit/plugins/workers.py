"""Tell an xdist worker from the controller. It holds no hooks and is not loaded with ``-p``."""

from __future__ import annotations

import pytest


def worker_id(config: pytest.Config) -> str | None:
    """This process's xdist worker id, or None when it is the controller.

    xdist injects ``workerinput`` into worker processes only, which is the documented way to tell the two apart.
    """
    workerinput = getattr(config, "workerinput", None)
    return workerinput["workerid"] if workerinput else None
