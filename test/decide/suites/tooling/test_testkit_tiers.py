"""The tier rule (``testkit/plugins/tiers.py``): each clause on a stand-in test, and ``-m`` on the marks its hook adds.

A stand-in test is a ``SimpleNamespace`` with the attributes the rule reads: its node id, its fixtures, the marks it
carries, and, when a test needs them, its parameters (``callspec``) and its function. A function whose code must name
something is built with ``exec`` from the plugin's own constants, so no test here names a backend or the forced-backend
variable in its code, and every test of this file is in ``ci``. One test collects a workload file in a child process.
"""

from __future__ import annotations

import functools
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from testkit.plugins import tiers

#: Where pytest runs from, so that pytest.ini loads the plugin.
SUITE = Path(tiers.__file__).resolve().parents[2]


def _item(nodeid="suites/tooling/test_stand_in.py::test_it", fixturenames=(), marks=(), **attributes):
    return SimpleNamespace(
        nodeid=nodeid,
        fixturenames=list(fixturenames),
        get_closest_marker=lambda name: SimpleNamespace(name=name) if name in marks else None,
        **attributes,
    )


def _function(source):
    namespace = {}
    exec(source, namespace)
    return namespace["probe"]


def _parameters(**params):
    return SimpleNamespace(params=params)


def test_a_test_that_needs_nothing_is_ci():
    assert tiers.tier_marks(_item()) == ("ci",)


def test_the_gurobi_cli_among_the_fixtures_keeps_a_test_out_of_ci():
    assert tiers.tier_marks(_item(fixturenames=["decidb_cli", tiers.GUROBI_CLI])) == ()


def test_a_gurobi_name_as_a_parameter_keeps_a_test_out_of_ci():
    for name in tiers.GUROBI_NAMES:
        assert tiers.tier_marks(_item(callspec=_parameters(backend=name))) == (), name
    assert tiers.tier_marks(_item(callspec=_parameters(backend="highs"))) == ("ci",)


def test_a_gurobi_name_inside_a_list_or_tuple_parameter_counts():
    nested = ("highs", [1, tiers.GUROBI_CLI])
    assert tiers.tier_marks(_item(callspec=_parameters(case=nested))) == ()
    keyed = {name: 1 for name in tiers.GUROBI_NAMES}  # data keyed by backend
    assert tiers.tier_marks(_item(callspec=_parameters(sizes=keyed))) == ("ci",)


def test_the_gurobi_cli_named_in_the_tests_code_keeps_it_out_of_ci():
    probe = _function(f"def probe():\n    return {tiers.GUROBI_CLI!r}\n")
    assert tiers.tier_marks(_item(function=probe)) == ()


def test_a_name_in_a_nested_function_counts():
    probe = _function(f"def probe():\n    return lambda: {tiers.GUROBI_CLI!r}\n")
    assert tiers.tier_marks(_item(function=probe)) == ()


def test_an_unforced_backend_keeps_a_test_out_of_ci():
    assert tiers.tier_marks(_item(fixturenames=[tiers.UNFORCED])) == ()


def test_a_test_that_names_the_forced_backend_variable_is_not_ci():
    # Python keeps a keyword argument's name only in a tuple constant.
    probe = _function(f"def probe(m):\n    return dict(m, {tiers.FORCE_VAR}='')\n")
    assert tiers.FORCE_VAR not in probe.__code__.co_consts
    assert tiers.tier_marks(_item(function=probe)) == ()


def test_a_wrapped_test_is_read_as_the_test_it_wraps():
    probe = _function(f"def probe(m):\n    return dict(m, {tiers.FORCE_VAR}='')\n")

    @functools.wraps(probe)
    def wrapper(*args, **kwargs):
        return probe(*args, **kwargs)

    assert tiers.tier_marks(_item(function=wrapper)) == ()


def test_the_tpch_copy_makes_a_workload_and_no_ci():
    assert tiers.tier_marks(_item(fixturenames=[tiers.TPCH_COPY])) == ("workloads",)


def test_a_test_under_suites_workloads_is_a_workload():
    assert tiers.tier_marks(_item(nodeid=f"{tiers.WORKLOADS_DIR}test_stand_in.py::test_it")) == ("workloads",)


def test_a_timing_test_is_not_ci():
    assert tiers.tier_marks(_item(marks=("timing",))) == ()


def test_a_large_scale_test_is_not_ci():
    assert tiers.tier_marks(_item(marks=("large_scale",))) == ()


def test_minus_m_selects_by_the_marks_the_hook_adds(tmp_path):
    def collect(mark):
        command = [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"]
        command += [f"--oracle-cache={tmp_path / 'c.json'}", "-m", mark, "suites/workloads/test_knapsack.py"]
        return subprocess.run(command, cwd=SUITE, capture_output=True, text=True, timeout=120)

    workloads = collect("workloads")
    assert workloads.returncode == 0, workloads.stdout + workloads.stderr
    assert [line for line in workloads.stdout.splitlines() if "::" in line] == [
        "suites/workloads/test_knapsack.py::test_q01_knapsack_binary"
    ]
    ci = collect("ci")
    assert ci.returncode == 5, ci.stdout + ci.stderr
