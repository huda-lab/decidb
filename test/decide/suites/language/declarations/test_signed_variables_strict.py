"""The twin of `test_signed_variables.py`: its tests that reach `compare_solutions`, run again and judged
against the oracle's whole model (`testkit/plugins/twins.py`). Written by `tools/migrate/p4_twins.py`, which keeps
`DEFECTS` and `UNJUDGED`."""

from suites.language.declarations import test_signed_variables as _module
from testkit.plugins.twins import twins

DEFECTS = {}
UNJUDGED = {
    name: (
        "its oracle_data holds l_extendedprice (and l_quantity) alone, and the answer's rows also show l_orderkey and "
        "l_linenumber, which sort first: compare_solutions' rank pairing lines the rows up wrongly"
    )
    for name in (
        'test_signed_default_preserved',
        'test_signed_integer',
        'test_signed_linear',
        'test_signed_lower_bound_only',
        'test_signed_mccormick',
        'test_signed_mccormick_asymmetric',
        'test_signed_strict_integer',
    )
}

globals().update(twins(_module, defects=DEFECTS, unjudged=UNJUDGED))
