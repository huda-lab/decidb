"""The suite's list of modes (``modes.sh``), which run_direct_matrix.sh and capture_suite_log.sh read: each function of
it, run by bash from ``test/decide``.

The variables come from ``testkit/harness/config.py``, so no test here names one in its code. A switch must be one the
kit reads: ``RunConfig`` ignores a variable it does not know, so a misspelled switch would run the suite in auto mode
under another mode's label.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from testkit.harness import config

#: Where the scripts source modes.sh from.
SUITE = Path(__file__).resolve().parents[2]

#: Each mode's label and switch, in the order the matrix runs them.
MODES = [
    ("auto", ""),
    ("off", f"{config.DIRECT_SOLVE_ENV}={config.DirectSolve.OFF}"),
    ("serializer", f"{config.VERIFY_SERIALIZER_ENV}=1"),
    ("highs", f"{config.FORCE_SOLVER_ENV}={config.Solver.HIGHS}"),
]


def _bash(command):
    return subprocess.run(
        ["bash", "-c", f"source modes.sh; {command}"], cwd=SUITE, capture_output=True, text=True, timeout=30
    )


def test_mode_labels_lists_the_four_modes_in_order():
    result = _bash("mode_labels")
    assert (result.returncode, result.stdout) == (0, ",".join(label for label, _ in MODES) + "\n"), result.stderr


@pytest.mark.parametrize(("label", "switch"), MODES, ids=[label for label, _ in MODES])
def test_mode_switch_gives_each_modes_switch(label, switch):
    result = _bash(f"mode_switch {label}")
    assert (result.returncode, result.stdout) == (0, switch + "\n"), result.stderr


def test_an_unknown_mode_returns_2_naming_the_labels():
    result = _bash("mode_switch nope")
    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr == "unknown mode 'nope' -- expected one of auto,off,serializer,highs\n"


def test_mode_variables_names_each_switchs_variable():
    result = _bash("mode_variables")
    expected = [config.DIRECT_SOLVE_ENV, config.VERIFY_SERIALIZER_ENV, config.FORCE_SOLVER_ENV]
    assert (result.returncode, result.stdout.splitlines()) == (0, expected), result.stderr


def test_each_switch_is_the_mode_the_suite_log_names():
    for label, _ in MODES:
        switch = _bash(f"mode_switch {label}").stdout.strip()
        environ = dict([switch.split("=")]) if switch else {}
        assert config.RunConfig.from_env(environ).mode_label() == (switch or "auto"), label
