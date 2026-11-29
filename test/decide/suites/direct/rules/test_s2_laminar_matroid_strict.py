"""The twin of `test_s2_laminar_matroid.py`: its tests that reach `compare_solutions`, run again and judged
against the oracle's whole model (`testkit/plugins/twins.py`). Written by `tools/migrate/p4_twins.py`, which keeps
`DEFECTS` and `UNJUDGED`."""

from suites.direct.rules import test_s2_laminar_matroid as _module
from testkit.plugins.twins import twins

DEFECTS = {}
UNJUDGED = {
    name: (
        "the oracle finds this case infeasible: agree_with_oracle checks that DeciDB raises the same error and never "
        "calls compare_solutions, so the twin has no answer to judge"
    )
    for name in (
        'test_s2_agrees_inside_a_parent_context[fixed_beyond_a_coarser_cap-wide_source]',
        'test_s2_data_cap_oracle_solver_and_direct_agree[aggregate_cap_below_zero]',
        'test_s2_data_cap_oracle_solver_and_direct_agree[cap_below_zero_at_the_finer_level]',
        'test_s2_data_cap_oracle_solver_and_direct_agree[fixed_rows_beyond_a_cap_at_the_finer_level]',
        'test_s2_data_cap_oracle_solver_and_direct_agree[strict_cap_of_zero]',
        'test_s2_oracle_solver_and_direct_agree[fixed_beyond_a_coarser_cap]',
        'test_s2_oracle_solver_and_direct_agree[fixed_beyond_the_division_through_a_row_with_no_department]',
        'test_s2_oracle_solver_and_direct_agree[fixed_beyond_the_global_cap]',
        'test_s2_oracle_solver_and_direct_agree[fixed_in_a_zero_cap_group_is_infeasible]',
        'test_s2_oracle_solver_and_direct_agree[fixed_to_both_values_is_infeasible]',
        'test_s2_oracle_solver_and_direct_agree[limit_below_zero_finest]',
        'test_s2_oracle_solver_and_direct_agree[merged_clauses_one_of_them_below_zero]',
    )
}

globals().update(twins(_module, defects=DEFECTS, unjudged=UNJUDGED))
