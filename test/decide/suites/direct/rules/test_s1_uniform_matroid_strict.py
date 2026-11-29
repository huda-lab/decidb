"""The twin of `test_s1_uniform_matroid.py`: its tests that reach `compare_solutions`, run again and judged
against the oracle's whole model (`testkit/plugins/twins.py`). Written by `tools/migrate/p4_twins.py`, which keeps
`DEFECTS` and `UNJUDGED`."""

from suites.direct.rules import test_s1_uniform_matroid as _module
from testkit.plugins.twins import twins

DEFECTS = {}
UNJUDGED = {
    name: (
        "the oracle finds this case infeasible: agree_with_oracle checks that DeciDB raises the same error and never "
        "calls compare_solutions, so the twin has no answer to judge"
    )
    for name in (
        'test_s1_leaves_a_constant_count_limit_beyond_1e20_to_the_solver[<=]',
        'test_s1_offset_count_body_oracle_solver_and_direct_agree[offset_-1_0_eq_global_0p5]',
        'test_s1_offset_count_body_oracle_solver_and_direct_agree[offset_-1_0_eq_local_per_0p5]',
        'test_s1_offset_count_body_oracle_solver_and_direct_agree[offset_-1_0_eq_per_0p5]',
        'test_s1_offset_count_body_oracle_solver_and_direct_agree[offset_-1_0_eq_top_per_0p5]',
        'test_s1_oracle_solver_and_direct_agree[count_star_affine_lower_per]',
        'test_s1_oracle_solver_and_direct_agree[count_star_eq_n/2]',
        'test_s1_oracle_solver_and_direct_agree[limit_eq_1p5]',
        'test_s1_oracle_solver_and_direct_agree[limit_eq_m0p5]',
        'test_s1_oracle_solver_and_direct_agree[limit_le_m0p5]',
        'test_s1_reducer_bound_oracle_solver_and_direct_agree[reducer_AVG(sm)*0p5_eq_global]',
        'test_s1_reducer_bound_oracle_solver_and_direct_agree[reducer_AVG(sm)*0p5_eq_local_per]',
        'test_s1_reducer_bound_oracle_solver_and_direct_agree[reducer_AVG(sm)*0p5_eq_per]',
        'test_s1_reducer_bound_oracle_solver_and_direct_agree[reducer_AVG(sm)*0p5_eq_top_per]',
        'test_s1_reducer_bound_oracle_solver_and_direct_agree[reducer_AVG(sm)_eq_local_per]',
        'test_s1_reducer_bound_oracle_solver_and_direct_agree[reducer_AVG(sm)_eq_per]',
        'test_s1_reducer_bound_oracle_solver_and_direct_agree[reducer_AVG(sm)_eq_top_per]',
        'test_s1_reducer_bound_oracle_solver_and_direct_agree[reducer_COUNT(cap)_eq_local_per]',
        'test_s1_reducer_bound_oracle_solver_and_direct_agree[reducer_COUNT(cap2)/2_eq_local_per]',
        'test_s1_reducer_bound_oracle_solver_and_direct_agree[reducer_COUNT(cap2)/2_eq_per]',
        'test_s1_reducer_bound_oracle_solver_and_direct_agree[reducer_MAX(cap)_eq_local_per]',
        'test_s1_reducer_bound_oracle_solver_and_direct_agree[reducer_MAX(cap)_eq_per]',
        'test_s1_reducer_bound_oracle_solver_and_direct_agree[reducer_SUM(sm)/2+1_eq_local_per]',
        'test_s1_reducer_bound_oracle_solver_and_direct_agree[reducer_SUM(sm)/2+1_eq_per]',
        'test_s1_reducer_bound_oracle_solver_and_direct_agree[reducer_SUM(sm)/2+1_eq_top_per]',
        'test_s1_reducer_bound_oracle_solver_and_direct_agree[reducer_SUM(sm)/2+1_ge_local_per]',
        'test_s1_reducer_bound_oracle_solver_and_direct_agree[reducer_SUM(sm)/2+1_ge_top_per]',
        'test_s1_reducer_bound_oracle_solver_and_direct_agree[reducer_SUM(sm)_eq_local_per]',
        'test_s1_reducer_bound_oracle_solver_and_direct_agree[reducer_SUM(sm)_eq_top_per]',
        'test_s1_reducer_bound_oracle_solver_and_direct_agree[reducer_offset_negation_sum_local_when]',
    )
}

globals().update(twins(_module, defects=DEFECTS, unjudged=UNJUDGED))
