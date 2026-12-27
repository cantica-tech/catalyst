"""A pull from a server, and the push that needs one, merge by part and ask (REQ-000146, FR-000627, FR-000628)."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

import schema_check
from catalyst import journal as j, serve, shared_merge, store
from catalyst.__main__ import main
from catalyst.corpus import load_corpus
from catalyst.deployment import load
from catalyst_fixtures import USERID, journal_entries
from test_catalyst_generated import _criterion_errors, _publish, _rewrite
from test_catalyst_serve import BOB, machines, server  # noqa: F401 (the two-machine fixtures)

KERNEL = Path(__file__).resolve().parent.parent / "framework" / "kernel"
ITEM_ID = f"ITEM-000001-{USERID}"
ITEM = "items/ITEM-000001-first-item.md"
KEY = j.WC + ITEM


def _text(project, rel: str = ITEM) -> str:
    return (load(project).root / rel).read_text(encoding="utf-8")


def _meet(machines, ada: tuple[str, str], bob: tuple[str, str]):  # noqa: F811
    """Ada's edit is on the server, Bob's still his own; returns Bob's project, at his machine."""
    _rewrite(load(machines("ada")), *ada, "ada")
    _rewrite(load(machines("bob")), *bob, "bob")
    machines("ada")
    assert _publish("ada") == 0
    return machines("bob")


def test_different_parts_land_through_a_server_without_a_question(machines, capsys):  # noqa: F811
    bob = _meet(machines, ("| Open |", "| Done |"), ("Text.", "Bob's text."))
    base = _text(bob)
    assert _publish("bob") == 0, capsys.readouterr().err
    merged = base.replace("| Open |", "| Done |")
    assert _text(bob) == merged
    dep = load(bob)
    assert _criterion_errors(dep) == [] and not [p for p in j.unjournaled(dep) if p.startswith(j.WC)]
    entry = next(e for e in journal_entries(dep.root) if e["artifact"] == "files merged with the shared copy")
    assert sorted(entry["authors"][KEY]) == ["ada", "bob"] and set(entry["versions"][KEY]) == {
        "base",
        "shared",
        "incoming",
    }
    ada = machines("ada")
    assert main(["share", "pull"]) == 0
    assert _text(ada) == merged


def test_a_contested_part_is_asked_about_then_the_shared_version_taken(machines, capsys):  # noqa: F811
    bob = _meet(machines, ("Text.", "Ada's text."), ("Text.", "Bob's text."))
    capsys.readouterr()
    push = ["share", "push", "-m", "his", "--as", "bob", "--yes"]
    for asks in (push, ["share", "pull"]):
        assert main(asks) == 3
        said = capsys.readouterr()
        assert "Ada's text." in said.out and "Bob's text." in said.out and "never an agent's" in said.err
        assert "Bob's text." in _text(bob) and "Ada's" not in _text(bob)
    code = re.search(r"\[([0-9a-f]{8})\]", said.out).group(1)
    assert main([*push, "--take-shared", code]) == 0, capsys.readouterr().err
    assert "Ada's text." in _text(bob) and "Bob's text." not in _text(bob)
    (entry,) = [e for e in journal_entries(load(bob).root) if e.get("contested")]
    assert entry["contested"] == {KEY: {"section:Description": "shared"}}
    assert schema_check.problems(entry, schema_check.load("journal-entry")) == []


def test_a_dispute_needs_the_right_the_server_checks(machines, capsys):  # noqa: F811
    """A server's own token grants no reconciliation level: the server would refuse the case, so nothing is written."""
    bob = _meet(machines, ("Text.", "Ada's text."), ("Text.", "Bob's text."))
    push = ["share", "push", "-m", "his", "--as", "bob", "--yes"]
    capsys.readouterr()
    assert main(push) == 3
    code = re.search(r"\[([0-9a-f]{8})\]", capsys.readouterr().out).group(1)
    signer = {"name": "Bob", "git_username": "bob", "userid": BOB, "reconciliation": "none"}
    with pytest.raises(store.ShareError, match="no reconciliation rights"):
        store.share_for(load(bob)).pull(lambda: signer, {code: shared_merge.DISPUTED})
    assert "Bob's text." in _text(bob)


def test_a_dispute_opens_a_case_that_reaches_the_server(machines, monkeypatch):  # noqa: F811
    real = serve._user
    monkeypatch.setattr(serve, "_user", lambda *a: {**real(*a), "reconciliation": "propose"})
    for who in ("ada", "bob"):
        folder = load(machines(who)).root / "reconciliations" / "templates"
        folder.mkdir(parents=True)
        shutil.copyfile(KERNEL / "templates" / "reconciliation.template.md", folder / "TEMPLATE-RECONCILIATION-v1.md")
    bob = _meet(machines, ("Text.", "Ada's text."), ("Text.", "Bob's text."))
    signer = {"name": "Bob", "git_username": "bob", "userid": BOB, "reconciliation": "propose"}
    share = store.share_for(load(bob))
    with pytest.raises(store.UnansweredError, match="push refused, nothing published") as asked:
        share.push(signer, "his")
    (q,) = asked.value.questions
    done = share.push(signer, "his", answers={q.code: shared_merge.DISPUTED})
    (case,) = done["cases"]
    assert schema_check.problems(done, schema_check.load("share-push")) == []
    assert "Ada's text." in _text(bob)
    ada = machines("ada")
    assert main(["share", "pull"]) == 0
    (art,) = load_corpus(load(ada)).artifacts[case]
    body = art.file.read_text(encoding="utf-8")
    assert "Ada's text." in body and "Bob's text." in body and art.get("Status").strip() == "Open"


@pytest.mark.parametrize("last", ["rename", "edit"])
@pytest.mark.parametrize("renames", ["ada", "bob"])
def test_an_entity_one_side_renamed_takes_the_others_edit_through_a_server(
    machines,  # noqa: F811
    capsys,
    monkeypatch,
    renames,
    last,
):
    """Whichever was journaled last: the old name's last state is its removal, or the other side's edit."""
    edits = "bob" if renames == "ada" else "ada"
    real = j.now
    earlier, later = "2026-01-01T10:00:00Z", "2026-01-01T11:00:00Z"
    machines(renames)
    monkeypatch.setattr(j, "now", lambda: later if last == "rename" else earlier)
    assert main(["rename", ITEM_ID, "--title", "A better name", "--as", renames, "--intent", "clearer"]) == 0
    monkeypatch.setattr(j, "now", lambda: earlier if last == "rename" else later)
    _rewrite(load(machines(edits)), "Text.", "Edited text.", edits)
    monkeypatch.setattr(j, "now", real)
    machines("ada")
    assert _publish("ada") == 0
    bob = machines("bob")
    assert _publish("bob") == 0, capsys.readouterr().err
    ada = machines("ada")
    assert main(["share", "pull"]) == 0
    for project in (bob, ada):
        root = load(project).root
        assert [p.name for p in (root / "items").glob("ITEM-*.md")] == ["ITEM-000001-a-better-name.md"]
        text = _text(project, "items/ITEM-000001-a-better-name.md")
        assert "A better name" in text.splitlines()[0] and "Edited text." in text
        assert not [p for p in j.unjournaled(load(project)) if p.startswith(j.WC)]
