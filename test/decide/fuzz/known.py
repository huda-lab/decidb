"""Today's failures, by defect: each seed a fuzzer fails on at HEAD, under the id its defect was reported by. A later
run labels a failure recorded here, alike in module, seed, solver and category, with that id, names it and counts it
apart, so only a new failure fails the run. A recorded seed the run reaches that no longer fails fails the run as well:
the fix of a defect takes its seeds out of here.

``solver`` is the one the run solved with (``runner.solver_of``), forced or the CLI's own choice. A generator steps
aside from the open defects the Q7 review lists, each where it draws: lifting an exclusion is the time to record the
seeds it fails.
"""

from __future__ import annotations

from collections.abc import Iterable

#: id -> (what is wrong, {(module, solver, category): failing seeds}).
DEFECTS: dict[str, tuple[str, dict[tuple[str, str, str], tuple[int, ...]]]] = {}


def defect_of(module: str, seed: int, solver: str, category: str) -> str:
    """The id a failure is recorded under, or "" for a new one."""
    failing = (module, solver, category)
    return next((defect for defect, (_, seeds) in DEFECTS.items() if seed in seeds.get(failing, ())), "")


def no_longer_failing(
    module: str, solver: str, seeds: Iterable[int], failed: Iterable[tuple[int, str]]
) -> dict[str, tuple[int, ...]]:
    """Each defect's recorded seeds among ``seeds``, of ``module`` and ``solver``, that ``failed`` -- the run's
    (seed, category) pairs -- no longer shows in their category."""
    ran, failed = set(seeds), set(failed)
    passing: dict[str, set[int]] = {}
    for defect, (_, records) in DEFECTS.items():
        for (recorded_module, recorded_solver, category), recorded in records.items():
            if (recorded_module, recorded_solver) != (module, solver):
                continue
            gone = {seed for seed in recorded if seed in ran and (seed, category) not in failed}
            if gone:
                passing.setdefault(defect, set()).update(gone)
    return {defect: tuple(sorted(seeds)) for defect, seeds in sorted(passing.items())}
