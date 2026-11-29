"""Every CLI command is named in catalyst-docs' cheat sheet (its chapter 31), so a new command is never left out of
it. Runs catalyst-docs' own checker against this checkout when catalyst-docs is checked out beside it (as in the
catalyst fleet); skipped, saying so, where it is not (CI)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CHECKER = ROOT.parent / "catalyst-docs" / "scripts" / "check_cheat_sheet.py"


@pytest.mark.skipif(not CHECKER.is_file(), reason="catalyst-docs is not checked out beside catalyst")
def test_the_cheat_sheet_names_every_cli_command():
    done = subprocess.run(
        [sys.executable, str(CHECKER), "--catalyst", str(ROOT)], check=False, capture_output=True, text=True
    )
    assert done.returncode == 0, (
        f"{done.stdout}{done.stderr}\nA new command goes into catalyst-docs' "
        "docs/guide/manual/31-cli-cheat-sheet.md (Parts 1, 2 and 4) with the change that adds it."
    )
