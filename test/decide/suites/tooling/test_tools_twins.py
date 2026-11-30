"""The twin writer (``tools/twins.py``): its ``--self-test`` runs it on its probe inputs, in throwaway folders and git
repositories, and passes when every probe gives its expected result.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

TOOL = Path(__file__).resolve().parents[2] / "tools" / "twins.py"


def test_the_twin_writer_passes_its_self_test():
    run = subprocess.run([sys.executable, "-B", str(TOOL), "--self-test"], capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.splitlines()[-1].startswith("self-test: ok")
