"""The DECIDE suite's test kit: the code the tests share, in layers, and the pytest plugins that load it.

The layers are the packages ``harness`` (run DeciDB and read what it printed), ``oracle`` (say what the right answer
is), ``judge`` (compare the two) and ``cases`` (state a problem as data). ``plugins`` holds the pytest plugins, which
``pytest.ini`` loads with ``-p``. Which package may import which is the contract of ``layers.py``; from
``test/decide``, ``python -m testkit.layers`` checks it. Phase 2 of the suite's redesign moves the shared code in
(``context/docs/testing/redesign.md``).
"""

from __future__ import annotations
