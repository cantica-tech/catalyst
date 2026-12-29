"""What is changed by hand is checked against the merge table when it is published (REQ-000149, FR-000640): what
others decide becomes a proposal for them, and the rest lands."""

from __future__ import annotations

import pytest

import test_catalyst_criterion as shared
from catalyst import by_hand, criterion as cr, merge_table, parts, provider
from catalyst.__main__ import main
from catalyst.corpus import load_corpus
from catalyst.deployment import load
from catalyst_fixtures import MODULE_YAML, journal_entries, write
from test_catalyst_criterion import allow_file_submodules, world  # noqa: F401
from test_catalyst_decided_by_role import TABLE
from test_catalyst_generated import _errors, _rewrite
from test_catalyst_merge_table import ROLES
from test_catalyst_proposals import ITEM
from test_catalyst_shared_merge import _text, pair  # noqa: F401 (the fixtures)

AGREE = {by_hand.PROPOSE: "yes"}


@pytest.fixture
def team(pair, monkeypatch):  # noqa: F811
    """Ada, an admin, turned the table on and shared it; Bob holds the roles in `held`."""
    dep = load(pair["ada"])
    write(dep.root / "modules" / "example-process" / "module.yaml", MODULE_YAML + ROLES + TABLE)
    dep = load(pair["ada"])
    merge_table.turn_on(dep, _signer(dep, "ada"))
    _push(pair, "ada")
    cr.sync(load(pair["bob"]))
    held: set[str] = set()
    monkeypatch.setattr(provider, "held_role_ids", lambda user, name: held if user["name"] == "Bob" else set())
    return pair, held


def _signer(dep, who: str) -> dict:
    admin = who == "ada"
    return {**(load_corpus(dep).user(who) or {}), "grants": ["cmd:*"] if admin else [], "reconciliation": "none"}


def _push(machines, who: str, merge: bool = True, **kw) -> cr.PushResult:
    dep = load(machines[who])
    done = cr.push(dep, _signer(dep, who), f"{who}'s work", open_pr=False, checker=_errors, **kw)
    if merge:
        shared.merge_topic(machines, done.branch)
    return done


def _case(machines, case: str, who: str = "bob"):
    dep = load(machines[who])
    return dep, load_corpus(dep).artifacts[case][0]


def test_what_others_decide_is_a_proposal_and_the_rest_lands(team):
    machines, _ = team
    _rewrite(load(machines["bob"]), "Second.", "Second, by Bob.", "bob")
    _rewrite(load(machines["bob"]), "| `AUTH` |", "| `DATA` |", "bob")
    before = _text(machines)
    with pytest.raises(by_hand.NotDecidedError, match="section Description, decided by editor"):
        _push(machines, "bob")
    assert _text(machines) == before  # nothing changed, nothing published
    (case,) = _push(machines, "bob", answers=AGREE).proposed
    landed = _text(machines)
    assert "Second, by Bob." not in landed and "| `DATA` |" in landed
    dep, art = _case(machines, case)
    from catalyst import proposals

    assert proposals.decided_by(dep, load_corpus(dep), art) == {"section Description": ["editor"]}
    assert (dep.root / proposals.info(dep, load_corpus(dep), art)["file"]).read_text(encoding="utf-8") == before
    cr.sync(load(machines["ada"]))
    from catalyst import edit

    dep, art = _case(machines, case, "ada")
    edit.reconcile(dep, load_corpus(dep), case, "accept", {**_signer(dep, "ada"), "reconciliation": "full"})
    assert _text(machines, "ada") == before


def test_who_decides_a_part_publishes_it(team):
    machines, held = team
    held.add("editor")
    _rewrite(load(machines["bob"]), "Second.", "Second, by Bob.", "bob")
    (found,) = cr.changes_by_hand(load(machines["bob"]), _signer(load(machines["bob"]), "bob"))
    assert found.decided == {"section:Description": ("editor",)} and not found.waits_for
    assert _push(machines, "bob").proposed == []
    assert "Second, by Bob." in _text(machines)


def test_an_admin_and_a_table_that_is_off_hold_nothing_back(team):
    machines, _ = team
    _rewrite(load(machines["ada"]), "Second.", "Second, by Ada.", "ada")
    merge_table.turn_off(load(machines["ada"]), _signer(load(machines["ada"]), "ada"))
    assert _push(machines, "ada").proposed == []
    cr.sync(load(machines["bob"]))
    _rewrite(load(machines["bob"]), "Fourth.", "Fourth, by Bob.", "bob")
    assert _push(machines, "bob").proposed == []


def test_a_status_moves_by_its_verb_and_not_by_hand(team, monkeypatch):
    machines, _ = team
    from catalyst import edit, permissions

    refused: list[str] = []
    real = permissions.refusal

    def say(dep, user, command, also=()):
        return "no" if command in refused else real(dep, user, command, also)

    monkeypatch.setattr(permissions, "refusal", say)
    dep = load(machines["bob"])
    edit.set_status(dep, load_corpus(dep), ITEM, "Done", _signer(dep, "bob"), ["done"])
    assert cr.changes_by_hand(dep, _signer(dep, "bob")) == []
    refused.append("status")  # the verb's entry, by someone who may not run it
    assert [f.waits_for for f in cr.changes_by_hand(dep, _signer(dep, "bob"))] == [{by_hand.STATUS: ()}]
    refused.clear()
    _rewrite(dep, "| Done |", "| Open |", "bob")
    assert cr.changes_by_hand(dep, _signer(dep, "bob")) == []  # as the shared copy has it
    _rewrite(dep, "| Open |", "| Done |", "bob")  # by hand, whoever may run the verb
    (case,) = _push(machines, "bob", answers=AGREE).proposed
    assert "| Open |" in _text(machines)
    assert "| Done |" in (load(machines["bob"]).root / "reconciliations" / f"{case}.proposed").read_text()


def test_a_rule_reworded_by_hand_is_the_rule_stewards(team):
    machines, held = team
    path = next((load(machines["bob"]).root / "rules").rglob("br-*.md"))
    rel = path.relative_to(load(machines["bob"]).root).as_posix()
    dep = load(machines["bob"])
    text = path.read_text(encoding="utf-8")
    from catalyst import journal

    path.write_text(text.rstrip("\n") + "\nReworded.\n", encoding="utf-8")
    journal.append(
        dep,
        journal.AppendRequest(command="/rule", action="update", artifact="x", targets=[], intent=["reword"],
                              files=[str(path)], actor="bob"),
    )  # fmt: skip
    (found,) = cr.changes_by_hand(dep, _signer(dep, "bob"))
    assert found.waits_for == {"*": ("rule-steward",)}
    (case,) = _push(machines, "bob", answers=AGREE).proposed
    assert _text(machines, rel=rel) == text and case
    held.add("rule-steward")


def test_only_an_admin_changes_what_the_table_says(team):
    machines, held = team
    held.add("editor")
    path = load(machines["bob"]).root / merge_table.MERGE
    path.write_text(path.read_text().replace('"editor"', '"author"', 1))
    with pytest.raises(cr.CriterionError, match="is no admin"):
        _push(machines, "bob")


def test_a_part_the_shared_copy_has_already_is_not_theirs(team):
    machines, _ = team
    _rewrite(load(machines["ada"]), "Second.", "Second, agreed.", "ada")
    _push(machines, "ada")
    _rewrite(load(machines["bob"]), "Second.", "Second, agreed.", "bob")  # the same words, from an older copy
    assert _push(machines, "bob").proposed == []


@pytest.mark.parametrize(
    ("was", "now", "names", "want"),
    [
        ("A1 B1 S1 U1", "A2 B2 S2 U2", ["field:A", "section:S"], "A1 B2 S1 U2"),
        ("A1 B1 S1 U1", "A1 S1 U1", ["field:B"], "A1 B1 S1 U1"),
        ("A1 S1 U1", "A1 B1 S1 U1", ["field:B"], "A1 S1 U1"),
        ("A1 S1 U1", "A2 U1", ["section:S"], "A2 S1 U1"),
        ("A1 S1 U1", "A1 S1", ["section:U"], "A1 S1 U1"),
        ("A1 S1", "A1 S1 U1", ["section:U"], "A1 S1"),
        ("A1 S1 U1", "A1 U1", ["section:S"], "A1 S1 U1"),
    ],
)
def test_parts_are_taken_back_and_the_others_kept(was, now, names, want):
    def text(short: str) -> str:
        rows = "".join(f"| **{x[0]}** | {x[1]} |\n" for x in short.split() if x[0] in "AB")
        sections = "\n".join(f"## {x[0]}\n\nText {x[1]}.\n" for x in short.split() if x[0] in "SU")
        return f"# T\n\n| Field | Value |\n|---|---|\n{rows}\n{sections}"

    got = by_hand.take_back(text(was), text(now), names)
    assert got == text(want) and parts.join(parts.entity(got)) == got


def test_the_command_asks_then_publishes(team, monkeypatch, capsys):
    machines, _ = team
    monkeypatch.chdir(machines["bob"])
    _rewrite(load(machines["bob"]), "Second.", "Second, by Bob.", "bob")
    signer = _signer(load(machines["bob"]), "bob")
    monkeypatch.setattr(provider, "signer", lambda dep, as_user=None, transport=None: signer)
    monkeypatch.setattr(cr, "_check", _errors)
    capsys.readouterr()
    assert main(["criterion", "push", "-m", "x", "--no-pr"]) == 3
    said = capsys.readouterr().out
    assert "section Description, decided by editor: becomes a proposal" in said and "this is advice" in said
    assert main(["criterion", "push", "-m", "x", "--no-pr", "--yes"]) == 3
    assert "re-run with `--propose`" in capsys.readouterr().err
    assert main(["criterion", "push", "-m", "x", "--no-pr", "--yes", "--propose"]) == 0
    assert "proposes what others decide" in capsys.readouterr().out
    assert [e for e in journal_entries(load(machines["bob"]).root) if e["command"] == "catalyst propose"]


def test_a_change_no_proposal_can_hold_stays_in_its_file(team, monkeypatch):
    from catalyst import proposals

    machines, _ = team
    _rewrite(load(machines["bob"]), "Second.", "Second, by Bob.", "bob")
    before = _text(machines)

    def refuse(*_, **__):
        raise proposals.ProposalError("not now")

    monkeypatch.setattr(proposals, "propose", refuse)
    with pytest.raises(cr.CriterionError, match=r"nothing was published: .*not now"):
        _push(machines, "bob", answers=AGREE)
    dep = load(machines["bob"])
    assert _text(machines) == before and not _errors(dep)
    assert "Put back" in journal_entries(dep.root)[-1]["intent"][0]
