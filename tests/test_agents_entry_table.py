"""`AGENTS.md`'s agent table matches what `catalyst agent install` does.

The table tells an agent which entry file is its own and whether it runs
catalyst's hooks (and so whether `AGENTS.md`'s "Without hooks" section
applies). Both facts live in `scripts/catalyst/agents.py`; this test keeps
the table from drifting away from them (the instruction-files guide: a
deterministic check belongs in a test, not in prose).
"""

from __future__ import annotations

import re
from pathlib import Path

from catalyst import agents

ROOT = Path(__file__).resolve().parents[1]


def _rows() -> list[tuple[str, str, str]]:
    """(agent, entry, install) for each row of the table under `| Agent |`."""
    lines = (ROOT / "AGENTS.md").read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("| Agent |"))
    rows = []
    for line in lines[start + 2 :]:
        if not line.startswith("|"):
            break
        cells = [c.strip() for c in line.strip("|").split("|")]
        rows.append((cells[0], cells[1], cells[2]))
    return rows


def _names(install: str) -> list[str]:
    """The `catalyst agent install` names a row's last cell gives, before its colon."""
    return re.findall(r"`([a-z][a-z-]*)`", install.split(":", 1)[0])


def test_every_installable_agent_is_in_the_table_once():
    listed = [name for _, _, install in _rows() for name in _names(install)]
    assert sorted(listed) == sorted(agents.AGENTS)


def test_a_row_says_mcp_only_exactly_when_its_agents_get_no_hooks():
    for agent, _, install in _rows():
        names = _names(install)
        if not names:
            continue
        hooked = [n for n in names if n not in agents.MCP_ONLY]
        if hooked:
            assert "hook" in install and "MCP only" not in install, f"{agent}: {hooked} get hooks"
        else:
            assert install.endswith("MCP only"), f"{agent}: {names} get the MCP server only"


def test_a_row_with_no_install_name_says_so():
    for agent, _, install in _rows():
        if not _names(install):
            assert install == "—" or install.startswith("none:"), f"{agent}: {install!r}"


def test_every_entry_file_exists():
    for agent, entry, _ in _rows():
        if entry == "this file":
            continue
        path = entry.strip("`")
        assert (ROOT / path).is_file(), f"{agent}: {path} is missing"
