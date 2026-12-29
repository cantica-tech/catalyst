"""A server refuses what the merge table it holds gives to others, and takes what a role decides without a command's
grant or a level (REQ-000149, FR-000639, FR-000640)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from catalyst import by_hand, edit, history, merge_table, provider, serve, store
from catalyst.__main__ import main
from catalyst.corpus import load_corpus
from catalyst.deployment import load
from catalyst_fixtures import MODULE_YAML, journal_entries, write
from test_catalyst_decided_by_role import TABLE
from test_catalyst_generated import _rewrite
from test_catalyst_merge_table import ROLES
from test_catalyst_proposals import ITEM
from test_catalyst_serve import _app, machines, server  # noqa: F401 (the fixtures)

KERNEL = Path(__file__).resolve().parent.parent / "framework" / "kernel"
WORDS = "| **Domain** | `AUTH` |", "| **Domain** | `DATA` |"


@pytest.fixture
def team(machines, server, monkeypatch, capsys):  # noqa: F811
    """Ada, an admin, turned the table on and published it; Bob holds the roles in `held`, no level and no grant."""
    root = load(machines("ada")).root
    write(root / "modules" / "example-process" / "module.yaml", MODULE_YAML + ROLES + TABLE)
    folder = root / "reconciliations" / "templates"
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(KERNEL / "templates" / "reconciliation.template.md", folder / "TEMPLATE-RECONCILIATION-v1.md")
    dep = load(machines("ada"))
    from catalyst import journal

    journal.append(
        dep,
        journal.AppendRequest(command="chore", action="update", artifact="module", targets=[], intent=["a table"],
                              files=[str(root / "modules/example-process/module.yaml"),
                                     str(folder / "TEMPLATE-RECONCILIATION-v1.md")], actor="ada"),
    )  # fmt: skip
    merge_table.turn_on(dep, _signer(dep, "ada"))
    held: set[str] = set()
    known = serve._user  # what the provider vouches for, on a server that takes its tokens
    admin = {"grants": ["cmd:*"], "reconciliation": "full"}
    monkeypatch.setattr(serve, "_user", lambda *a: {**(u := known(*a)), **(admin if u["name"] != "Bob" else {})})
    monkeypatch.setattr(provider, "held_role_ids", lambda user, name: held if user["name"] == "Bob" else set())
    _push(machines, "ada")
    store.share_for(load(machines("bob"))).pull()
    capsys.readouterr()
    return machines, held, _app(server)


def _signer(dep, who: str) -> dict:
    return {**(load_corpus(dep).user(who) or {}), "grants": ["cmd:*"] if who == "ada" else [], "reconciliation": "none"}


def _push(at, who: str, **answers) -> dict:
    dep = load(at(who))
    return store.share_for(dep).push(_signer(dep, who), f"{who}'s work", answers=answers)


def _item(at, who: str) -> str:
    dep = load(at(who))
    return load_corpus(dep).artifacts[ITEM][0].file.read_text(encoding="utf-8")


def test_the_client_offers_a_proposal_and_the_server_takes_it(team):
    at, _, app = team
    _rewrite(load(at("bob")), "Text.", "Bob's text.", "bob")
    seq = app.head()["seq"]
    with pytest.raises(by_hand.NotDecidedError):
        _push(at, "bob")
    assert app.head()["seq"] == seq
    done = _push(at, "bob", **{by_hand.PROPOSE: "yes"})
    assert len(done["proposed"]) == 1 and app.head()["seq"] == seq + 1  # with no reconciliation level
    assert "Bob's text." not in _item(at, "bob")


def test_the_server_refuses_what_a_client_did_not_ask_about(team, monkeypatch):
    at, held, app = team
    _rewrite(load(at("bob")), "Text.", "Bob's text.", "bob")
    monkeypatch.setattr(by_hand, "settle", lambda *a: [])
    seq = app.head()["seq"]
    with pytest.raises(store.ShareError, match=r"others decide .*section Description, decided by editor"):
        _push(at, "bob")
    assert app.head()["seq"] == seq
    held.add("editor")
    _push(at, "bob")
    assert app.head()["seq"] == seq + 1


def test_the_server_refuses_a_table_no_admin_changed(team, monkeypatch):
    at, held, _ = team
    held.add("editor")
    path = load(at("bob")).root / merge_table.MERGE
    path.write_text(path.read_text().replace('"editor"', '"author"', 1))
    from catalyst import journal

    journal.append(
        load(at("bob")),
        journal.AppendRequest(command="chore", action="update", artifact="x", targets=[], intent=["mine"],
                              files=[str(path)], actor="bob"),
    )  # fmt: skip
    with pytest.raises(store.ShareError, match="is no admin"):
        _push(at, "bob")
    monkeypatch.setattr(by_hand, "settle", lambda *a: [])
    with pytest.raises(store.ShareError, match="is no admin"):
        _push(at, "bob")


def test_who_decides_every_part_decides_the_case_there_too(team, monkeypatch):
    at, held, app = team
    dep = load(at("ada"))
    text = _item(at, "ada")
    from catalyst import proposals

    case = proposals.propose(dep, load_corpus(dep), ITEM, text.replace("Text.", "Ada's text."), {**_signer(dep, "ada"), "reconciliation": "full"}).id  # fmt: skip
    _push(at, "ada")
    store.share_for(load(at("bob"))).pull()
    dep = load(at("bob"))
    held.add("editor")
    edit.reconcile(dep, load_corpus(dep), case, "reject", _signer(dep, "bob"))
    held.clear()  # the server's word, not the client's
    seq = app.head()["seq"]
    with pytest.raises(store.ShareError, match="has no reconciliation rights"):
        _push(at, "bob")
    known = serve._user
    with monkeypatch.context() as m:  # no level decides what the table gives to a role
        m.setattr(serve, "_user", lambda *a: {**known(*a), "reconciliation": "full"})
        with pytest.raises(store.ShareError, match="may not decide it: section Description is decided by editor"):
            _push(at, "bob")
    held.add("editor")
    _push(at, "bob")
    assert app.head()["seq"] == seq + 1


def test_a_change_by_right_needs_no_grant_and_only_that(team):
    at, held, _ = team
    held.add("editor")
    dep = load(at("bob"))
    edit.edit(dep, load_corpus(dep), ITEM, {}, {"Description": "Decided."}, _signer(dep, "bob"), [])
    entry = journal_entries(dep.root)[-1]
    fetch = history.git_blob(dep)
    table = serve._Table(dep, load_corpus(dep), {"editor"}, fetch)
    assert entry["decided_as"] == ["editor"] and table.by_right(entry)
    assert not serve._Table(dep, load_corpus(dep), {"author"}, fetch).by_right(entry)
    assert not table.by_right({k: v for k, v in entry.items() if k != "decided_as"})
    _rewrite(dep, *WORDS, "bob")
    forged = {**journal_entries(dep.root)[-1], "decided_as": ["editor"]}
    assert not table.by_right(forged)  # a part no line covers


def test_the_command_publishes_through_a_server(team, capsys, monkeypatch):
    at, _, _ = team
    dep = load(at("bob"))
    _rewrite(dep, "Text.", "Bob's text.", "bob")
    signer = _signer(dep, "bob")
    monkeypatch.setattr(provider, "signer", lambda dep, as_user=None, transport=None: signer)
    capsys.readouterr()
    assert main(["share", "push", "-m", "x"]) == 3
    said = capsys.readouterr().out
    assert "becomes a proposal with --propose" in said and "advice" not in said
    assert main(["share", "push", "-m", "x", "--yes", "--propose", "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)["proposed"]) == 1
