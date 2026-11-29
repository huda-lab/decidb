"""The twin of `test_inner_when.py`: its tests that reach `compare_solutions`, run again and judged
against the oracle's whole model (`testkit/plugins/twins.py`). Written by `tools/migrate/p4_twins.py`, which keeps
`DEFECTS` and `UNJUDGED`."""

from suites.language.reducers import test_inner_when as _module
from testkit.plugins.twins import twins

DEFECTS = {}
UNJUDGED = {
    "test_when_with_parallel_sum_and_offset": (
        "it names x alone among the decisions it passes compare_solutions, and the query decides y too: the oracle's "
        "y_<i> have no column to line up with"
    )
}

globals().update(twins(_module, defects=DEFECTS, unjudged=UNJUDGED))
