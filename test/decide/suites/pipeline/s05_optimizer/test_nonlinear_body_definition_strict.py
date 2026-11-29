"""The twin of `test_nonlinear_body_definition.py`: its tests that reach `compare_solutions`, run again and judged
against the oracle's whole model (`testkit/plugins/twins.py`). Written by `tools/migrate/p4_twins.py`, which keeps
`DEFECTS` and `UNJUDGED`."""

from suites.pipeline.s05_optimizer import test_nonlinear_body_definition as _module
from testkit.plugins.twins import twins

DEFECTS = {}
UNJUDGED = {}

globals().update(twins(_module, defects=DEFECTS, unjudged=UNJUDGED))
