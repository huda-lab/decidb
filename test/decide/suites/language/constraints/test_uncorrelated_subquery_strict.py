"""The twin of `test_uncorrelated_subquery.py`: its tests that reach `compare_solutions`, run again and judged
against the oracle's whole model (`testkit/plugins/twins.py`). Written by `tools/migrate/p4_twins.py`, which keeps
`DEFECTS` and `UNJUDGED`."""

from suites.language.constraints import test_uncorrelated_subquery as _module
from testkit.plugins.twins import twins

DEFECTS = {}
UNJUDGED = {}

globals().update(twins(_module, defects=DEFECTS, unjudged=UNJUDGED))
