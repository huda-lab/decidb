"""Phase 4's codemods (``tools/migrate/p4_*.py``): each one's ``--self-test``, which runs the codemod on its probe
inputs, in throwaway folders and git repositories, and passes when every probe gives its expected result.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

MIGRATE = Path(__file__).resolve().parents[2] / "tools" / "migrate"
CODEMODS = ("p4_judges.py", "p4_twins.py", "p4_scope_imports.py")


@pytest.mark.parametrize("codemod", CODEMODS)
def test_each_phase_4_codemod_passes_its_self_test(codemod):
    run = subprocess.run(
        [sys.executable, "-B", str(MIGRATE / codemod), "--self-test"], capture_output=True, text=True, timeout=120
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.splitlines()[-1].startswith("self-test: ok")
