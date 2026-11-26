"""Tell an xdist worker from the controller, and a distributed run from a serial one. It holds no hooks and is not
loaded with ``-p``."""

from __future__ import annotations

import pytest


def worker_id(config: pytest.Config) -> str | None:
    """This process's xdist worker id, or None when it is the controller.

    xdist injects ``workerinput`` into worker processes only, which is the documented way to tell the two apart.
    """
    workerinput = getattr(config, "workerinput", None)
    return workerinput["workerid"] if workerinput else None


def is_distributed(config: pytest.Config) -> bool:
    """Whether this process is the controller of a distributed run, whose tests run in xdist workers.

    xdist registers its ``dsession`` plugin only then, at the end of ``pytest_configure``: ``-n 0`` turns distribution
    off, ``-p no:xdist`` never loads xdist, and a worker runs its tests itself. So ask after configure.
    """
    return config.pluginmanager.has_plugin("dsession")
