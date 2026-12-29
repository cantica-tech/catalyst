"""`catalyst merge report` (REQ-000145, STEP-000220): what the merge table would have decided, part by part, from the
versions and the roles the journal records."""

from __future__ import annotations

import json

import pytest

import schema_check
import test_catalyst_criterion as shared
from catalyst import criterion as cr, journal as j, merge_report, merge_table, provider, serve
from catalyst.__main__ import main
from catalyst.deployment import load
from catalyst_fixtures import MODULE_YAML, USERID, make_project, write
from test_catalyst_criterion import allow_file_submodules, world  # noqa: F401 (the shared-criterion fixtures)
from test_catalyst_generated import _rewrite
from test_catalyst_merge_table import MERGE, ROLES

ITEM = "items/ITEM-000001-first-item.md"
PATH = j.WC + ITEM
ROLE_IDS = {
    "eve": ["editor"],
    "ed": ["editor"],
    "ann": ["author"],
    "abe": ["author"],
    "adam": ["catalyst-admin"],
    "both": ["author", "editor"],
    "nora": [],
    "old": None,  # an entry from before roles were recorded
}


def _text(title="One", status="Open", targets="`br-AUTH-000001`", domain="`AUTH`", desc="Text.", notes="None.") -> str:
    rows = {"ID": "`ITEM-000001`", "Status": status, "Targets": targets, "Domain": domain}
    table = "".join(f"| **{k}** | {v} |\n" for k, v in rows.items())
    head = f"# `ITEM-000001-{USERID}` — {title}\n\n| Field | Value |\n|---|---|\n{table}"
    return f"{head}\n## Description\n\n{desc}\n\n## Notes\n\n{notes}\n"


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A project whose module's table has an editor decide and an author write; other parts are an admin's."""
    found = make_project(tmp_path, git=True)
    module = found / ".criterion" / "modules" / "example-process" / "module.yaml"
    write(module, MODULE_YAML + ROLES + MERGE)
    if not (found / ".criterion" / ".git").exists():
        shared.git(found / ".criterion", "init", "-q")
    monkeypatch.chdir(found)
    return found


class Journal:
    """Writes versions and entries as two people's commands and a merge do."""

    def __init__(self, project, path: str = PATH):
        self.dep, self.path, self.n = load(project), path, 0

    def blob(self, text: str | None) -> str | None:
        if text is None:
            return None
        sha = serve.blob_sha(text.encode())
        serve.store_blobs(self.dep.root, {sha: text.encode()})
        return sha

    def entry(self, actor: str, files: list[tuple[str | None, str | None]], **more) -> None:
        self.n += 1
        made = {
            "timestamp": f"2026-12-{self.n:02d}T00:00:00Z",
            "actor": actor,
            "command": "/x",
            "action": "update",
            "artifact": "ITEM-000001",
            "targets": [],
            "intent": ["x"],
            "files": [{"path": self.path, "before": self.blob(b), "after": self.blob(a)} for b, a in files],
            "writer": "catalyst/0",
            **more,
        }
        if ROLE_IDS.get(actor) is not None:
            made["role_ids"] = ROLE_IDS[actor]
        j.write(self.dep, made)

    def met(self, base, ours: list[tuple[str, str]], theirs: list[tuple[str, str]], merged=None, by="ann") -> None:
        """`theirs` is shared and `ours` is not yet, each a chain of (who, their version); then the two meet."""
        for chain in (theirs, ours):
            before = base
            for who, text in chain:
                self.entry(who, [(before, text)])
                before = text
        sides = zip(("base", "shared", "incoming"), (base, theirs[-1][1], ours[-1][1]), strict=True)
        versions = {self.path: {k: self.blob(v) for k, v in sides}}
        if merged is None:
            self.entry(by, [], action="conflict", stopped=[self.path], versions=versions)
        else:
            self.entry(by, [(ours[-1][1], merged)], versions=versions)


def _parts(project, since=None) -> dict[str, dict]:
    report = merge_report.build(load(project), since)
    assert schema_check.problems(report, schema_check.load("merge-report")) == []
    merge_report.render(report)
    return {p["part"]: p for m in report["meetings"] for f in m["files"] for p in f["parts"]}


# --- the verdicts ------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("ours", "theirs", "want"),
    [
        ("eve", "ann", ("role", "incoming")),  # who decides stands over who writes, in either order
        ("ann", "eve", ("role", "shared")),
        ("ann", "abe", ("tie", None)),
        ("eve", "ed", ("tie", None)),
        ("both", "eve", ("tie", None)),  # the strongest of a person's roles
        ("nora", "ann", ("role", "shared")),
        ("nora", "adam", ("proposals", None)),  # an admin counts only where the line names one
        ("old", "ann", ("unknown", None)),
    ],
)
def test_one_value_both_changed_is_decided_by_standing(project, ours, theirs, want):
    Journal(project).met(_text(), [(ours, _text(desc="Ours."))], [(theirs, _text(desc="Theirs."))])
    found = _parts(project)
    assert list(found) == ["section:Description"]
    p = found["section:Description"]
    assert (p["result"], p["stands"]) == want
    assert [s["name"] for s in p["incoming"]["by"]] == [ours] and [s["name"] for s in p["shared"]["by"]] == [theirs]


def test_parts_one_side_changed_land_or_are_proposals(project):
    ours = _text(desc="Ours.", notes="Ours.", domain="`OTHER`")
    Journal(project).met(_text(), [("ann", ours)], [("eve", _text(title="Two", status="Done"))])
    found = _parts(project)
    assert {k: p["result"] for k, p in found.items()} == {
        "title": "lands",
        "field:Status": "workflow",  # the table does not say who may move it
        "field:Domain": "lands",
        "section:Description": "lands",
        "section:Notes": "proposal",
    }
    assert found["section:Notes"]["covered"] is False and found["section:Description"]["covered"] is True
    assert found["title"]["incoming"] is None and found["title"]["stands"] == "shared"


def test_a_part_no_line_covers_is_an_admins(project):
    Journal(project).met(_text(), [("adam", _text(notes="Ours."))], [("ann", _text(notes="Theirs."))])
    p = _parts(project)["section:Notes"]
    assert (p["result"], p["stands"], p["covered"]) == ("role", "incoming", False)


def test_a_list_combines_unless_one_side_may_not_write_it(project):
    base, ours = _text(targets="`br-A-1`, `br-A-2`"), _text(targets="`br-A-1`, `br-A-2`, `br-A-3`")
    merged = _text(targets="`br-A-1`, `br-A-3`")
    Journal(project).met(base, [("eve", ours)], [("ed", _text(targets="`br-A-1`"))], merged)
    p = _parts(project)["field:Targets"]
    assert (p["result"], p["how"], p["differs"]) == ("both", "list", False)


def test_a_list_someone_merged_otherwise_differs(project):
    ours = _text(targets="`br-A-1`, `br-A-3`")
    Journal(project).met(_text(targets="`br-A-1`"), [("eve", ours)], [("ed", _text(targets="`br-A-2`"))], ours)
    p = _parts(project)["field:Targets"]
    assert (p["result"], p["differs"], p["now"]) == ("both", True, "incoming")


def test_a_status_both_moved_is_a_persons(project):
    Journal(project).met(_text(), [("eve", _text(status="Done"))], [("ed", _text(status="Dropped"))])
    assert _parts(project)["field:Status"]["result"] == "workflow"


def test_the_same_change_twice_is_nothing_to_decide(project):
    ours, theirs = _text(desc="Same.", title="Ours"), _text(desc="Same.", title="Theirs")
    Journal(project).met(_text(), [("ann", ours)], [("abe", theirs)])
    found = _parts(project)
    assert found["section:Description"]["result"] == "same" and found["title"]["result"] == "tie"


# --- who changed a part ------------------------------------------------------------------------
def test_the_strongest_who_changed_it_counts_on_the_shared_side_and_the_last_on_the_other(project):
    theirs = [("eve", _text(desc="Eve's.")), ("abe", _text(desc="Eve's, by Abe."))]
    ours = [("eve", _text(desc="Eve again.")), ("ann", _text(desc="Ann's."))]
    Journal(project).met(_text(), ours, theirs)
    p = _parts(project)["section:Description"]
    assert p["shared"]["standing"] == "decides" and p["incoming"]["standing"] == "writes"
    assert (p["result"], p["stands"]) == ("role", "shared")
    assert [w["name"] for w in p["shared"]["by"]] == ["abe", "eve"]  # the last one first


def test_who_changed_another_part_has_no_say_in_this_one(project):
    theirs = [("eve", _text(title="Eve's")), ("abe", _text(title="Eve's", desc="Abe's."))]
    Journal(project).met(_text(), [("ann", _text(desc="Ann's."))], theirs)
    found = _parts(project)
    assert found["section:Description"]["result"] == "tie"
    assert [w["name"] for w in found["title"]["shared"]["by"]] == ["eve"]


def test_a_merge_wrote_only_what_neither_side_held(project):
    """The shared version is itself a merge Abe pushed: Eve's part in it is still hers."""
    log = Journal(project)
    base, eves = _text(), _text(desc="Eve's.")
    abes = _text(title="Abe's")
    merged = _text(title="Abe's", desc="Eve's.")
    log.met(base, [("abe", abes)], [("eve", eves)], merged, by="abe")
    log.entry("ann", [(base, _text(desc="Ann's."))])
    sides = {"base": base, "shared": merged, "incoming": _text(desc="Ann's.")}
    versions = {PATH: {k: log.blob(v) for k, v in sides.items()}}
    log.entry("ann", [], action="conflict", stopped=[PATH], versions=versions)
    p = _parts(project, "2026-12-05")["section:Description"]
    assert [w["name"] for w in p["shared"]["by"]] == ["eve"] and p["stands"] == "shared"


def test_who_settles_by_taking_the_other_version_did_not_write_it(project):
    log = Journal(project)
    ours, theirs = _text(desc="Ann's."), _text(desc="Eve's.")
    log.met(_text(), [("ann", ours)], [("eve", theirs)])
    log.entry("ann", [(ours, theirs)])  # she takes Eve's
    p = _parts(project)["section:Description"]
    assert [w["name"] for w in p["shared"]["by"]] == ["eve"] and p["stands"] == "shared"


def test_a_version_nobody_journaled_is_unknown(project):
    log = Journal(project)
    base, ours = _text(), _text(desc="Ours.")
    log.entry("ann", [(base, ours)])
    versions = {PATH: {"base": log.blob(base), "shared": log.blob(_text(desc="By hand.")), "incoming": log.blob(ours)}}
    log.entry("ann", [], action="conflict", stopped=[PATH], versions=versions)
    p = _parts(project)["section:Description"]
    assert p["result"] == "unknown" and p["shared"]["by"][0]["name"] == "not recorded"


# --- what happened -----------------------------------------------------------------------------
def test_a_choice_against_the_table_is_listed(project, capsys):
    ours, theirs = _text(desc="Ann's."), _text(desc="Eve's.")
    Journal(project).met(_text(), [("ann", ours)], [("eve", theirs)], merged=ours)
    p = _parts(project)["section:Description"]
    assert (p["stands"], p["now"], p["differs"]) == ("shared", "incoming", True)
    assert main(["merge", "report"]) == 0
    text = capsys.readouterr().out
    assert "eve's would stand, ann's kept as a proposal; the incoming one stands now" in text
    assert "1 file(s) met: 1 decided by role" in text


def test_correcting_the_table_corrects_the_report(project):
    Journal(project).met(_text(), [("ann", _text(desc="Ann's."))], [("eve", _text(desc="Eve's."))])
    assert _parts(project)["section:Description"]["result"] == "role"
    rule = {"type": "ITEM", "part": "section:Description", "decides": ["editor", "author"]}
    write(project / ".criterion" / merge_table.MERGE, json.dumps({"format": 1, "rules": [rule]}))
    p = _parts(project)["section:Description"]
    assert (p["result"], p["line"]) == ("tie", "IAM/merge.json")


def test_trying_again_from_one_version_counts_once(project):
    log = Journal(project)
    theirs = [("eve", _text(desc="Eve's."))]
    log.met(_text(), [("ann", _text(desc="Ann's."))], theirs)
    log.met(_text(), [("ann", _text(desc="Ann's, again."))], theirs)
    report = merge_report.build(load(project))
    assert [m["time"][:10] for m in report["meetings"]] == ["2026-12-06"] and report["counts"]["role"] == 1


def test_since_and_an_empty_report(project, capsys):
    Journal(project).met(_text(), [("ann", _text(desc="A."))], [("eve", _text(desc="E."))])
    assert _parts(project, "2027-01-01") == {}
    assert main(["merge", "report", "--since", "2027-01-01"]) == 0
    assert "No recorded merge of two people's work since 2027-01-01" in capsys.readouterr().out
    assert main(["merge", "report", "--since", "soon"]) == 1
    assert "not an ISO 8601 timestamp" in capsys.readouterr().err
    assert main(["merge", "report", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["files"] == 1


# --- files of other kinds ----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("rel", "kind"),
    [
        (ITEM, "ITEM"),
        ("items/items.md", None),
        ("IAM/gates.json", "IAM"),
        ("IAM/signers.jsonl", None),
        ("rules/domains/br-AUTH-authentication.md", "domain"),
        ("rules/domains/domains.md", None),
        ("rules/rules.md", None),
        ("rules/framework/fw-AUTH-rules.md", "rule"),
        ("items/templates/TEMPLATE-ITEM-v1.md", None),
        ("version.txt", None),
    ],
)
def test_what_the_table_calls_a_file(project, rel, kind):
    assert merge_report.kind_of(load(project), rel) == kind


def test_rules_meet_one_by_one_and_a_removed_file_whole(project):
    def rules(a: str, b: str) -> str:
        return f"# Rules\n\n### `br-AUTH-000001` — A\n\n{a}\n\n### `br-AUTH-000002` — B\n\n{b}\n"

    log = Journal(project, j.WC + "rules/framework/fw-AUTH-rules.md")
    ROLE_IDS["rae"] = ["rule-steward"]
    log.met(rules("a", "b"), [("ann", rules("a2", "b"))], [("rae", rules("a3", "b3"))])
    found = _parts(project)
    assert {k: (p["result"], p["stands"]) for k, p in found.items()} == {
        "rule:br-AUTH-000001": ("role", "shared"),
        "rule:br-AUTH-000002": ("lands", "shared"),
    }


def test_a_file_one_side_removed_is_one_part(project):
    log = Journal(project)
    base, ours = _text(), _text(desc="Ours.")
    log.entry("adam", [(base, None)])
    log.entry("ann", [(base, ours)])
    versions = {PATH: {"base": log.blob(base), "shared": None, "incoming": log.blob(ours)}}
    log.entry("ann", [], action="conflict", stopped=[PATH], versions=versions)
    p = _parts(project)["file"]
    assert (p["result"], p["stands"]) == ("role", "shared") and p["shared"]["by"][0]["name"] == "adam"


def test_a_version_that_is_gone_is_said(project, capsys):
    log = Journal(project)
    ours = _text(desc="Ours.")
    log.entry("ann", [(_text(), ours)])
    versions = {PATH: {"base": log.blob(_text()), "shared": "0" * 39 + "1", "incoming": log.blob(ours)}}
    log.entry("ann", [], action="conflict", stopped=[PATH], versions=versions)
    assert _parts(project) == {}
    assert main(["merge", "report"]) == 0
    assert "cannot be read here" in capsys.readouterr().out


# --- end to end, on git ------------------------------------------------------------------------
def test_a_real_conflict_is_reported_then_settled(world, monkeypatch):  # noqa: F811
    held = {"ada": ["catalyst-admin"], "bob": ["contributor"]}
    monkeypatch.setattr(provider, "recorded_roles", lambda dep, actor: held.get(actor))
    bob = world["bob"]
    _rewrite(load(world["ada"]), "Text.", "Text by Ada.", "ada")
    _rewrite(load(bob), "Text.", "Text by Bob.", "bob")
    shared.merge_topic(world, shared.push(world, "ada", "hers").branch)
    with pytest.raises(cr.CriterionConflict):
        shared.push(world, "bob", "his")
    (met,) = merge_report.build(load(bob))["meetings"]
    (part,) = met["files"][0]["parts"]
    assert met["stopped"] and not met["settled"] and part["now"] is None
    assert (part["result"], part["stands"], part["covered"]) == ("role", "shared", False)
    assert part["shared"]["by"][0]["name"] == "ada"  # her entry is on the shared branch only
    # Bob settles it by hand, keeping his own text over hers: against the table
    root = load(bob).root
    shared.git(root, "rebase", "-q", "-X", "theirs", "origin/criterion")
    shared.merge_topic(world, shared.push(world, "bob", "his after all").branch)
    shared.git(root, "fetch", "-q", "origin")
    (met,) = merge_report.build(load(bob))["meetings"]
    (part,) = met["files"][0]["parts"]
    assert met["settled"] and (part["now"], part["differs"]) == ("incoming", True)


def test_the_report_says_whether_the_table_decides_who_changes_a_part(project, monkeypatch):
    """On or off, it settles no merge (REQ-000149)."""
    off = merge_report.build(load(project))
    assert off["on"] is False and "settles no merge" in (told := merge_report.render(off)) and "It is off" in told
    monkeypatch.setattr(merge_report.merge_table, "agreed", lambda dep: [])
    on = merge_report.build(load(project))
    assert on["on"] is True and "It is on" in merge_report.render(on)
    assert schema_check.problems(on, schema_check.load("merge-report")) == []
