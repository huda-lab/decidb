"""Each DeciDB setting: the binary and ``SETTINGS`` name the same ones, and each starts at its default, reads back a
value it takes and refuses a value out of its range.

``SETTINGS`` is the list a new setting joins: until it does, the first test fails. A refusal is a message of
``context/docs/language/errors.md`` §5, which has no place in the query: it names its setting, states what is wrong and
stops, so a test checks its kind and the setting's name, and the fragment it quotes where it quotes one. Each entry
cites the guide section that documents its setting.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from testkit.harness.config import DECIDE_DEBUG_ENV, DIRECT_SOLVE_ENV


@dataclass(frozen=True, kw_only=True)
class Setting:
    """A setting: its name; its default as ``duckdb_settings()`` reads it; a value it takes, as SQL, and how that value
    reads back; a value it refuses, as SQL, and the fragment the refusal quotes (``at``) when it quotes one."""

    name: str
    default: str
    value: str
    read_back: str
    refused: str
    at: str | None = None
    cites: tuple[str, ...] = ()


SETTINGS = (
    Setting(name="decide_debug", default="", value="'tree'", read_back="tree", refused="'bogus'", at="bogus"),
    Setting(
        name="decide_direct_solve", default="auto", value="'off'", read_back="off", refused="'x'", cites=("guide §10",)
    ),
    Setting(
        name="decide_frame_limit", default="10000000", value="5", read_back="5", refused="0", cites=("guide §5.6",)
    ),
    Setting(
        name="decide_l0_tolerance",
        default="0.0001",
        value="0.001",
        read_back="0.001",
        refused="1e-7",
        cites=("guide §5",),
    ),
    Setting(name="decide_mip_gap", default="0.0", value="0.5", read_back="0.5", refused="-1", cites=("guide §8.3",)),
    Setting(
        name="diagnose_decide_categorical_ratio",
        default="0.1",
        value="0.5",
        read_back="0.5",
        refused="0",
        cites=("guide §8.2",),
    ),
    Setting(
        name="diagnose_decide_escape_rate",
        default="0.8",
        value="0.5",
        read_back="0.5",
        refused="0",
        cites=("guide §8.2",),
    ),
    Setting(
        name="diagnose_decide_infeasible_slack_scope",
        default="query",
        value="'expanded'",
        read_back="expanded",
        refused="'x'",
        at="x",
        cites=("guide §8.2",),
    ),
    Setting(
        name="diagnose_decide_min_categories",
        default="20",
        value="5",
        read_back="5",
        refused="0",
        cites=("guide §8.2",),
    ),
)

_EACH = pytest.mark.parametrize("setting", SETTINGS, ids=lambda setting: setting.name)


def _value(name: str) -> str:
    return f"SELECT value FROM duckdb_settings() WHERE name = '{name}'"


def test_the_binary_and_the_list_name_the_same_settings(decidb_cli):
    rows, _ = decidb_cli.execute(
        "SELECT name FROM duckdb_settings() WHERE name LIKE '%decide%' OR name LIKE '%decidb%' ORDER BY name"
    )
    assert [name for (name,) in rows] == sorted(setting.name for setting in SETTINGS)


@_EACH
def test_a_setting_starts_at_its_default(decidb_cli, setting):
    # The run's mode variables set two settings when DeciDB starts (``DeciDBCli._setting_args``); empty, each is unset.
    rows, _ = decidb_cli.with_env({DIRECT_SOLVE_ENV: "", DECIDE_DEBUG_ENV: ""}).execute(_value(setting.name))
    assert rows == [(setting.default,)]


@_EACH
def test_a_setting_reads_back_a_value_it_takes(decidb_cli, setting):
    # A query that sets a setting runs in a process of its own (``process.py``), or, for a leading SET of
    # decide_direct_solve, in a session kept for that value; it reads the value back either way.
    rows, _ = decidb_cli.execute(f"SET {setting.name} = {setting.value}; {_value(setting.name)}")
    assert rows == [(setting.read_back,)]


@_EACH
def test_a_setting_refuses_a_value_out_of_range(decidb_cli, setting):
    decidb_cli.assert_error_at(
        f"SET {setting.name} = {setting.refused}", kind="Invalid Input Error", at=setting.at, word=setting.name
    )
