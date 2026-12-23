"""The proof that each fuzzer can fail: every deliberately broken oracle a module carries reports a mismatch within a
few seeds. ``make decide-fuzz`` runs it; it lives outside ``suites/``, so ``make decide-test`` does not.
"""

import os

import pytest

from fuzz import runner
from fuzz.runner import judge
from testkit.harness.config import SOLVER_ENV

#: How many seeds a broken oracle may take to find a mismatch.
BROKEN_SEEDS = 25
PASSING = {"ok", "refused"}


def finds_wrong(module, model, seed: int, outcomes: dict) -> bool:
    """Whether ``model`` judges the CLI wrong on a spelling of the seed's case, under direct solve off. A broken oracle
    mostly asks the very queries the true one does, so ``outcomes`` runs each script once."""
    case = module.generate(seed, model)
    expected = case.reference.expected()
    for script in case.scripts.values():
        if script not in outcomes:
            outcomes[script] = runner.execute(runner.session("off", os.environ.get(SOLVER_ENV), script))
    return any(judge(case, expected, outcomes[script])[0] not in PASSING for script in case.scripts.values())


@pytest.mark.parametrize("name", runner.MODULES)
def test_each_broken_oracle_reports_a_mismatch(name):
    """Every broken oracle of the module finds the CLI wrong within a few seeds: a fuzzer whose oracle cannot fail
    proves nothing."""
    module = runner.load(name)
    outcomes: dict = {}
    for broken, model in module.BROKEN.items():
        seeds = range(1, BROKEN_SEEDS + 1)
        found = any(finds_wrong(module, model, seed, outcomes) for seed in seeds)
        assert found, f"{name}: {broken} finds nothing wrong in seeds {seeds.start}..{seeds.stop - 1}"
