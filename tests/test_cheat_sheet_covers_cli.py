"""Every CLI command is named in catalyst-docs' cheat sheet (its chapter 31), so a new command is never left out of
it: `scripts/check_cheat_sheet.py` against the page, when catalyst-docs is checked out beside catalyst (as in the
catalyst fleet); skipped, saying so, where it is not (CI)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import check_cheat_sheet  # noqa: E402

CHECKER = ROOT / "scripts" / "check_cheat_sheet.py"


@pytest.mark.skipif(not check_cheat_sheet.SHEET.is_file(), reason="catalyst-docs is not checked out beside catalyst")
def test_the_cheat_sheet_names_every_cli_command():
    done = subprocess.run([sys.executable, str(CHECKER)], check=False, capture_output=True, text=True)
    assert done.returncode == 0, (
        f"{done.stdout}{done.stderr}\nA new command goes into catalyst-docs' "
        "docs/guide/manual/31-cli-cheat-sheet.md (Parts 1, 2 and 4) with the change that adds it."
    )


def test_a_command_counts_only_when_written_as_one():
    sheet = "Run `catalyst monitor --branch main`, or the `signal settle` row. Review the diff."
    assert check_cheat_sheet.named(sheet, "catalyst monitor")
    assert check_cheat_sheet.named(sheet, "catalyst signal settle")
    assert not check_cheat_sheet.named(sheet, "catalyst review")  # the word alone is not the command
    assert not check_cheat_sheet.named("`catalyst review-changes`", "catalyst review")
