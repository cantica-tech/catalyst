"""`catalyst module audit` (REQ-000134, fw-IDENTITY-000020): a module's standard role-ownership audit."""

import json
from pathlib import Path

from catalyst.__main__ import main
from catalyst.module_audit import audit

KERNEL = Path(__file__).resolve().parents[1] / "framework" / "kernel"

MANIFEST = """id: {id}
name: {id}
version: 1.0.0
description: Fixture module.
grounding_type: rule
commands:
  - name: plan
    description: Plan
roles:
{roles}
"""


def _module(base: Path, mid: str, roles: str, text: str = "") -> Path:
    mod = base / f"catalyst-{mid}"
    (mod / "migrations" / "1.0.0").mkdir(parents=True)
    (mod / "module.yaml").write_text(MANIFEST.format(id=mid, roles=roles), encoding="utf-8")
    (mod / "README.md").write_text(text, encoding="utf-8")
    (mod / "migrations" / "1.0.0" / "m.md").write_text("Before, the `catalyst-admin` did it.\n", encoding="utf-8")
    return mod


OWN = '  - id: planner\n    name: Planner Lead\n    actions: ["/plan"]\n    reconciliation: full'


def test_a_module_with_its_own_roles_only_passes(tmp_path):
    mod = _module(tmp_path, "plans", OWN, "The Planner Lead plans (`/plan`).\n")
    found = audit(mod, KERNEL, others=[])
    assert (found.module, found.errors, found.warnings) == ("plans", [], [])


def test_a_kernel_role_or_another_modules_role_is_reported(tmp_path):
    other = _module(tmp_path, "boards", "  - id: board-keeper\n    name: Board Keeper\n    actions: []")
    roles = (
        OWN
        + '\n  - id: catalyst-admin\n    name: Admin\n    actions: ["/plan"]\n  - id: developer\n    actions: ["/plan"]'
    )
    roles += '\n  - id: helper\n    name: Helper\n    actions: ["/status"]'
    mod = _module(tmp_path, "plans", roles, "Only a Rule Steward or the Board Keeper may.\nAn Admin may.\n")
    found = audit(mod, KERNEL, others=[other])
    said = "\n".join(found.errors)
    assert "'catalyst-admin' is the kernel's role" in said
    assert "'developer' has no name" in said
    assert "'helper' grants /status, which is not one of this module's commands" in said
    assert "README.md:1: names the kernel's role 'Rule Steward'" in said
    assert "README.md:1: names module boards's role 'Board Keeper'" in said
    assert "migrations" not in said  # history
    assert any("README.md:2: mentions the kernel's role 'Admin'" in w for w in found.warnings)


def test_a_role_name_broken_across_a_line_is_reported_on_the_line_it_starts(tmp_path):
    """BUG-000070: the audit read line by line, so "the Rule" / "Stewards" escaped it."""
    mod = _module(tmp_path, "plans", OWN, "Settled by\nthe Rule\nStewards.\n")
    assert audit(mod, KERNEL, others=[]).errors == ["README.md:2: names the kernel's role 'Rule Steward'"]


def test_the_command_exits_1_on_an_error_and_prints_json(tmp_path, capsys):
    mod = _module(tmp_path, "plans", OWN, "Ask a `rule-steward`.\n")
    assert main(["module", "audit", str(mod), "--kernel", str(KERNEL), "--json"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["module"] == "plans" and out["errors"] == ["README.md:1: names the kernel's role id 'rule-steward'"]
