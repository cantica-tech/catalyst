"""`catalyst gate --list` (REQ-000150): the approval gates, the pull-request gates and the landing policy in one
listing, as text (FR-000641, TEST-000630) and as JSON (FR-000642, TEST-000631)."""

from __future__ import annotations

import json

import pytest

import schema_check
from catalyst import gates, landing
from catalyst.__main__ import main
from catalyst_fixtures import MODULE_YAML, write
from test_catalyst_gates import GATES, _iam
from test_catalyst_history import lived  # noqa: F401 (the fixture)
from test_catalyst_landing import ROLES
from test_catalyst_pr_gates import DEFAULTS

WHEN = {"id": "item-open", "covers": {"type": "ITEM", "to": "Open"}, "when": "Status is set", "approvals": 1}


@pytest.fixture
def project(lived):  # noqa: F811
    """The lived project, whose module declares pull-request rules, with the roles gates and policies name."""
    root = lived[0] / ".criterion"
    _iam(lived[0], None)
    write(root / "IAM" / "roles" / "roles.json", json.dumps(ROLES))
    write(root / "modules" / "example-process" / "module.yaml", MODULE_YAML + DEFAULTS)
    return lived[0]


def _files(project) -> dict:
    """Every file of the criterion with its bytes, to show that a listing writes nothing."""
    return {p: p.read_bytes() for p in (project / ".criterion").rglob("*") if p.is_file()}


def _run(project, capsys, *argv) -> tuple[int, str]:
    capsys.readouterr()
    code = main(["--project", str(project), "gate", "--list", *argv])
    return code, capsys.readouterr().out


def _json(project, capsys) -> tuple[int, dict]:
    code, out = _run(project, capsys, "--json")
    payload = json.loads(out)
    assert schema_check.problems(payload, schema_check.load("gate-list")) == []
    return code, payload


def _declare(project, gates_doc=None, landing_doc=None):
    root = project / ".criterion"
    for path, doc in ((gates.GATES, gates_doc), (landing.LANDING, landing_doc)):
        if doc is not None:
            write(root / path, doc if isinstance(doc, str) else json.dumps(doc))


def test_every_kind_is_listed_with_its_source(project, capsys):
    doc = {
        "gates": [*GATES["gates"], {**WHEN, "role": "Reviewer"}],
        "pull_requests": {"off": ["cites-an-artifact"], "propose": [{"id": "reopen", "type": "ITEM", "to": "Open"}]},
    }
    _declare(project, doc, landing.policy("open"))
    before = _files(project)
    code, out = _run(project, capsys)
    assert code == 0 and _files(project) == before
    for line in (
        "  auth-rules: 2 approval(s) from Reviewer for rules of domain AUTH (project)",
        "  item-done: 1 approval(s) from Reviewer for ITEM entering Done (project)",
        "  item-open: 1 approval(s) from Reviewer for ITEM entering Open when Status is set (project)",
        "  no-finished-item: no cited artifact (ITEM) is Done (module:example-process)",
        "  item-done: a merge proposes ITEM → Done, for its owner to confirm (module:example-process)",
        "  reopen: a merge proposes ITEM → Open, for its owner to confirm (project)",
        "landing policy open, from IAM/landing.json:",
    ):
        assert line in out.splitlines()
    assert "cites-an-artifact" not in out  # turned off: not in force


def test_a_kind_with_nothing_declared_says_none(project, capsys):
    write(project / ".criterion" / "modules" / "example-process" / "module.yaml", MODULE_YAML)
    code, out = _run(project, capsys)
    assert code == 0 and out.splitlines().count("  none") == 3
    assert "landing policy standard, from the kernel's standard policy (no IAM/landing.json):" in out
    code, payload = _json(project, capsys)
    assert code == 0 and payload["approval"] == [] and payload["pull_requests"] == {"block": [], "propose": []}


def test_the_landing_rules_read_as_landing_show_prints_them(project, capsys):
    _, out = _run(project, capsys)
    assert main(["--project", str(project), "landing", "show"]) == 0
    shown = [line for line in capsys.readouterr().out.splitlines() if line.startswith("  ")]
    assert shown and out.splitlines()[-len(shown) :] == shown


def test_pull_requests_turned_off_are_said(project, capsys):
    _declare(project, landing_doc={**landing.policy("standard"), "pull_requests": False})
    assert "pull requests are off" in _run(project, capsys)[1]
    assert _json(project, capsys)[1]["landing"]["pull_requests"] is False


@pytest.mark.parametrize("bad", ["{", {"gates": [{"id": "x"}]}], ids=["not JSON", "a malformed gate"])
def test_malformed_approval_gates_are_reported_and_the_rest_is_listed(project, capsys, bad):
    _declare(project, bad)
    code, out = _run(project, capsys)
    assert code == 1 and "ERROR   IAM/gates.json" in out
    assert "not read: its declaration is malformed" in out and "  none" not in out.splitlines()
    assert "no-finished-item" in out and "landing policy standard" in out
    code, payload = _json(project, capsys)
    assert code == 1 and payload["approval"] is None and payload["problems"]


def test_a_malformed_pull_request_rule_is_reported_beside_the_others(project, capsys):
    _declare(project, {**GATES, "pull_requests": {"off": ["nope"]}})
    code, payload = _json(project, capsys)
    assert code == 1 and payload["problems"] == ["IAM/gates.json pull_requests.off: nope is no module's default rule"]
    assert len(payload["approval"]) == 2 and len(payload["pull_requests"]["block"]) == 2


@pytest.mark.parametrize("bad", ["{", {"policy": "x", "rules": "no"}], ids=["not JSON", "malformed rules"])
def test_a_malformed_landing_policy_is_reported_and_the_rest_is_listed(project, capsys, bad):
    _declare(project, GATES, bad)
    code, out = _run(project, capsys)
    assert code == 1 and "ERROR   IAM/landing.json" in out and "auth-rules" in out
    code, payload = _json(project, capsys)
    assert code == 1 and payload["landing"] is None and len(payload["approval"]) == 2


def test_the_json_holds_every_gate_the_text_lists(project, capsys):
    _declare(project, GATES)
    _, out = _run(project, capsys)
    code, payload = _json(project, capsys)
    policy = payload["landing"]["policy"]
    ids = [g["id"] for g in payload["approval"]]
    ids += [r["id"] for kind in ("block", "propose") for r in payload["pull_requests"][kind]]
    ids += [*(r["id"] for r in policy["rules"]), "default"]
    assert code == 0 and payload["problems"] == []
    assert [line.split(":")[0].strip() for line in out.splitlines() if line.startswith("  ")] == ids


@pytest.mark.parametrize(
    "more",
    [["HEAD~1..HEAD"], ["--rules"], ["--proposals"], ["--decline", "abc", "ITEM-000001"], ["--protect"]],
    ids=lambda m: m[0],
)
def test_a_range_or_another_mode_is_refused(project, capsys, more):
    capsys.readouterr()
    assert main(["--project", str(project), "gate", "--list", *more]) == 2
    said = capsys.readouterr()
    assert said.out == "" and ("a commit range" if more[0].startswith("HEAD") else more[0]) in said.err
