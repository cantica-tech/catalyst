"""Roles grant commands (owner decision D5, R4.6; INV-16, rr-META-011): a
writing verb refuses a signer none of whose roles grants its command."""

from __future__ import annotations

import json

import pytest

from catalyst import permissions
from catalyst.__main__ import main
from catalyst.deployment import load
from catalyst_fixtures import USERID, write
from test_catalyst_edit import _project

ITEM = f"ITEM-000001-{USERID}"

COC = """# Rules of Development

## 4. Slash-command entry points

- `/create <type> <title>` (`/create-item`) — create an artifact.
- `/status` — change a status.
- `/user` (`/user-add`, `/user-remove`) — the users.
- `/journal` (`/journal-restore`) — the journal.
- `/reconcile` — reconciliation cases.
- `/share` — sharing the criterion.

When the user enters `/status`, run `catalyst status set`.

## 5. Next
"""

ROLES = {
    "roles": [
        {"name": "Developer", "actions": ["implement things", "/status on tasks"], "reconciliation": "propose"},
        {"name": "Onboarder", "actions": ["/user-add"], "reconciliation": "none"},
        {"name": "Lead", "actions": ["*"], "reconciliation": "full"},
        {"name": "Admin", "actions": ["/user"], "reconciliation": "full"},
    ]
}


@pytest.fixture
def team(tmp_path, monkeypatch, capsys):
    project = _project(tmp_path)
    root = project / ".criterion"
    write(root / "CODE-OF-CONDUCT.md", COC)
    write(root / "IAM" / "roles" / "roles.json", json.dumps(ROLES))
    users = json.loads((root / "IAM" / "users" / "users.json").read_text(encoding="utf-8"))
    users["users"] += [
        {"name": "Bob", "git_username": "bob", "roles": ["Developer"], "active": True, "userid": "B0bB0bB0"},
        {"name": "Cy", "git_username": "cy", "roles": ["Onboarder"], "active": True, "userid": "Cy0Cy0Cy"},
        {"name": "Dee", "git_username": "dee", "roles": ["Lead"], "active": True, "userid": "De3De3De"},
        {"name": "Eve", "git_username": "eve", "roles": ["Developer"], "active": False, "userid": "Ev3Ev3Ev"},
    ]
    write(root / "IAM" / "users" / "users.json", json.dumps(users))
    monkeypatch.chdir(project)
    capsys.readouterr()
    return project


def _user(name: str, roles: list[str], grants: list[str] = ()) -> dict:
    """A signer as catalyst-users presents it: its roles shown, its grants from the token (fw-IDENTITY-000008)."""
    return {"name": name, "roles": roles, "grants": list(grants)}


def test_what_a_role_grants(team):
    dep = load(team)
    developer = _user("Bob", ["Developer"], ["cmd:status", "reconcile:propose"])
    assert permissions.grants(dep, developer) == {"status"}  # a reconciliation level is no command
    assert permissions.grants(dep, _user("Dee", ["Lead"], ["cmd:*"])) == {"*"}
    assert permissions.grants(dep, _user("Ada", ["Admin"])) == set()  # a role's name grants nothing: its grants do
    assert permissions.required(dep, "/status on tasks") == ["status"]
    assert permissions.required(dep, "/user-add") == ["user-add", "user"]
    assert permissions.required(dep, "create", ("create-item", "create-nothing")) == ["create", "create-item"]
    assert permissions.required(dep, "chore") is None  # a tier is not a command
    assert permissions.required(dep, "/implement") is None  # nor a command the deployment lacks
    onboarder = _user("Cy", ["Onboarder"], ["cmd:user-add"])
    assert permissions.refusal(dep, onboarder, "/user-add") is None  # an alias grants itself
    assert permissions.refusal(dep, onboarder, "/user-remove") is not None
    assert permissions.refusal(dep, _user("Ada", ["Admin"], ["cmd:user"]), "/user-remove") is None  # and its aliases


def test_a_writing_verb_refuses_what_no_role_grants(team, capsys):
    assert main(["status", "set", ITEM, "Done", "--as", "bob", "--intent", "the work is finished and checked"]) == 0
    capsys.readouterr()
    assert main(["new", "ITEM", "--title", "Another", "--as", "bob", "--field", "Domain=AUTH"]) == 1
    err = capsys.readouterr().err
    assert "Bob (Developer) may not run /create" in err and "Grant it in catalyst-users" in err
    assert main(["new", "SUB", "--title", "A sub", "--as", "dee", "--field", f"Item={ITEM}"]) == 0  # `*`


def test_a_deactivated_user_signs_nothing(team, capsys):
    assert main(["status", "set", ITEM, "Done", "--as", "eve"]) == 1
    assert "eve is disabled" in capsys.readouterr().err  # disabled in catalyst-users, never deleted


def test_warn_mode_writes_and_says_why(team, capsys):
    pointer = team / "app.catalyst"
    data = json.loads(pointer.read_text(encoding="utf-8"))
    data["role_check"] = "warn"
    pointer.write_text(json.dumps(data), encoding="utf-8")
    assert main(["new", "SUB", "--title", "A sub", "--as", "bob", "--field", f"Item={ITEM}"]) == 0
    assert "may not run /create" in capsys.readouterr().err


# BUG-000050 (rr-META-000011): every writing verb checks the grant of the command its change is for; `propose` alone
# needs none, only the reconciliation level (BUG-000101, tests/test_catalyst_proposals.py).
VERBS = [
    (["id", "next", "ITEM"], "create"),
    (["rename", ITEM, "--title", "Renamed"], "create"),
    (["edit", ITEM, "--field", "Domain=AUTH"], "create"),
    (["link", ITEM, "Targets", ITEM], "create"),
    (["unlink", ITEM, "Targets", ITEM], "create"),
    (["repair", "derived"], "create"),
    (["approve", ITEM, "--gate", "any"], "status"),
    (["landing", "init", "--policy", "open"], "share"),
    (["reconcile", "RECON-000001-x", "close"], "reconcile"),
]


@pytest.mark.parametrize(("argv", "command"), VERBS, ids=[" ".join(v[0][:2]) for v in VERBS])
def test_each_writing_verb_needs_its_commands_grant(team, capsys, argv, command):
    assert main([*argv, "--as", "cy"]) == 1
    assert f"may not run /{command}" in capsys.readouterr().err


def test_a_verb_of_the_deployments_own_is_checked_by_its_name(team, capsys):
    coc = team / ".criterion" / "CODE-OF-CONDUCT.md"
    coc.write_text(
        coc.read_text(encoding="utf-8").replace("## 5. Next", "- `/link` — cite IDs.\n\n## 5. Next"), encoding="utf-8"
    )
    assert main(["link", ITEM, "Targets", ITEM, "--as", "cy"]) == 1
    assert "may not run /link" in capsys.readouterr().err


def test_warn_mode_lets_an_ungranted_verb_through_with_a_warning(team, capsys):
    pointer = team / "app.catalyst"
    data = json.loads(pointer.read_text(encoding="utf-8"))
    data["role_check"] = "warn"
    pointer.write_text(json.dumps(data), encoding="utf-8")
    assert main(["id", "next", "ITEM", "--as", "cy"]) == 0
    assert "may not run /create" in capsys.readouterr().err


def test_every_full_reconciler_of_the_kernels_roles_may_run_reconcile():
    """BUG-000064: a `full` level is only usable with the `/reconcile` grant (fw-IDENTITY-000008)."""
    from pathlib import Path

    template = Path(__file__).resolve().parents[1] / "framework" / "kernel" / "templates" / "roles.template.json"
    roles = json.loads(template.read_text(encoding="utf-8"))["roles"]
    full = [r for r in roles if r.get("reconciliation") == "full" and r.get("scope") != "criterion"]
    assert {r["id"] for r in full} >= {"rule-steward", "release-manager"}
    for role in full:
        assert {"/reconcile", "*"} & set(role["actions"]), role["id"]


def test_the_kernels_roles_are_overarching_and_grant_only_kernel_commands():
    """REQ-000134, fw-IDENTITY-000020: the kernel keeps its overarching roles, and they grant its own commands."""
    from pathlib import Path

    kernel = Path(__file__).resolve().parents[1] / "framework" / "kernel"
    roles = json.loads((kernel / "templates" / "roles.template.json").read_text(encoding="utf-8"))["roles"]
    assert [r["id"] for r in roles] == [
        "contributor",
        "rule-steward",
        "release-manager",
        "observer",
        "catalyst-admin",
        "criterion-admin",
    ]
    section4 = (kernel / "rules-of-development.template.md").read_text(encoding="utf-8")
    for role in roles:
        for action in role["actions"]:
            if action.startswith("/"):
                assert f"`{action}" in section4, (role["id"], action)  # a kernel §4 command
    assert next(r for r in roles if r["id"] == "rule-steward")["actions"].count("/rule") == 1


MODULE_ROLES = """id: planner
name: Planner
version: 1.0.0
description: A module with roles of its own.
grounding_type: rule
commands:
  - name: plan
    description: Plan
  - name: review
    description: Review
roles:
  - id: planner-lead
    name: Planner Lead
    actions: ["/plan", "/review"]
    reconciliation: full
  - id: reviewer
    name: Reviewer
    actions: ["/review"]
  - id: catalyst-admin
    name: Admin
    actions: ["/plan"]
  - id: product-owner
    actions: ["/plan"]
"""


def test_a_module_declares_its_own_roles(tmp_path):
    """REQ-000134, fw-IDENTITY-000014: `roles` in module.yaml declares roles; an entry with no name declares none."""
    from module_loader import load_module

    write(tmp_path / "planner" / "module.yaml", MODULE_ROLES)
    manifest = load_module(module_dir=tmp_path / "planner")
    assert [(r.id, r.name, r.actions, r.reconciliation) for r in manifest.roles][:2] == [
        ("planner-lead", "Planner Lead", ["/plan", "/review"], "full"),
        ("reviewer", "Reviewer", ["/review"], "none"),
    ]
    assert [r.declared for r in manifest.roles] == [True, True, True, False]


def test_the_roles_document_composes_the_kernels_then_each_modules_own_roles(tmp_path):
    """fw-IDENTITY-000020: each role under its owner; a kernel id, a clash and the old grant form are left out."""
    from types import SimpleNamespace

    from module_loader import load_module

    write(tmp_path / "planner" / "module.yaml", MODULE_ROLES)
    write(
        tmp_path / "other" / "module.yaml",
        MODULE_ROLES.replace("id: planner\n", "id: other\n", 1).replace("name: Planner\n", "name: Other\n", 1),
    )
    planner = load_module(module_dir=tmp_path / "planner")
    other = load_module(module_dir=tmp_path / "other")
    kernel = [
        {"id": "contributor", "name": "Contributor", "actions": ["/status"]},
        {"id": "catalyst-admin", "name": "Admin", "actions": ["*"]},
    ]
    dep = SimpleNamespace(installed=lambda: [planner, other])
    document, skipped = permissions.roles_document(dep, kernel)
    assert [(r["id"], r["owner"], r["actions"]) for r in document["roles"]] == [
        ("contributor", "kernel", ["/status"]),
        ("catalyst-admin", "kernel", ["*"]),
        ("planner-lead", "planner", ["/plan", "/review"]),
        ("reviewer", "planner", ["/review"]),
    ]
    assert kernel[0] == {"id": "contributor", "name": "Contributor", "actions": ["/status"]}  # left as it is
    said = "\n".join(skipped)
    assert "module planner: 'catalyst-admin' is the kernel's role" in said
    assert "module planner: role entry 'product-owner' has no name" in said
    assert "module other: role 'planner-lead' is already module planner's" in said


def test_role_document_prints_the_kernels_roles_and_other_role_verbs_refuse(team, capsys):
    assert main(["role", "document"]) == 0
    roles = {r["id"]: r for r in json.loads(capsys.readouterr().out)["roles"]}
    assert "/reconcile" in roles["rule-steward"]["actions"] and roles["rule-steward"]["owner"] == "kernel"
    assert main(["role", "add", "Planner"]) == 1
    assert "catalyst role document" in capsys.readouterr().err


def test_an_entrys_command_needs_the_grant_the_cli_needs(team):
    """REQ-000144: what `catalyst serve` checks of each entry a push brings."""
    dep = load(team)

    def why(command: str, *grants: str) -> str | None:
        entry = {"command": command, "artifact": ITEM}
        return permissions.entry_refusal(dep, _user("Bob", ["Developer"], list(grants)), entry)

    assert "cmd:status" in (why("/status") or "") and why("/status", "cmd:status") is None
    assert why("/status", "cmd:*") is None
    assert why("/create-item", "cmd:create-item") is None and why("/create-item", "cmd:status")
    assert why("catalyst approve", "cmd:status") is None and why("catalyst approve")  # the command it serves
    assert why("catalyst edit", "cmd:create") is None and why("catalyst edit", "cmd:status")
    assert why("chore") is None and why("/no-such-command") is None  # as in the CLI
    assert why("catalyst new", "create:ITEM") is None and "may not create ITEM" in (why("catalyst new") or "")
