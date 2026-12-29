"""What the journal records for the merge report (REQ-000145, STEP-000219): the signer's roles on every entry, the
three versions of a file both sides changed on a merge's, and one entry for a push, pull or landing that stopped."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

import schema_check
import test_catalyst_criterion as shared
from catalyst import criterion as cr, derived, journal as j, merge_record, provider, serve, store
from catalyst.__main__ import main
from catalyst.deployment import load
from catalyst_fixtures import journal_entries
from test_catalyst_criterion import allow_file_submodules, world  # noqa: F401 (the shared-criterion fixtures)
from test_catalyst_generated import _rewrite, _with_steps
from test_catalyst_identity import ALICE, FIELDS, ISSUER, deployment  # noqa: F401 (the provider's fixture)
from test_catalyst_serve import _app, _edit, machines, server  # noqa: F401 (the two-machine fixtures)
from test_catalyst_serve_identity import _claims, _entry, _line, _push, seeded  # noqa: F401 (a provider's server)
from test_catalyst_serve_landing import _admin_pushes, _lander, _note, _push as _share, _signs, repo  # noqa: F401

ITEM = "items/ITEM-000001-first-item.md"
KEY = j.WC + ITEM


def _stops(root: Path) -> list[dict]:
    """The entries that record a merge that stopped."""
    return [e for e in journal_entries(root) if e.get("stopped")]


def _content(root: Path, sides: dict) -> dict[str, str]:
    """What each version of an entry's `versions` holds, read from the criterion's own git."""
    return {k: shared.git(root, "cat-file", "blob", sha) for k, sha in sides.items()}


# --- roles -----------------------------------------------------------------------------------
def _signs_as(who, *roles: str, administers: tuple[str, ...] = ()) -> None:
    who["now"] = dataclasses.replace(ALICE, roles=roles, administers=administers)


def test_an_entry_records_the_installed_roles_its_signer_holds(deployment, capsys):  # noqa: F811
    project, who = deployment
    _signs_as(who, "contributor", "offline_access", "payroll-manager", "rule-steward")
    assert main(["new", "ITEM", "--title", "Signed", *FIELDS]) == 0
    entry = journal_entries(project / ".criterion")[-1]
    assert entry["role_ids"] == ["contributor", "rule-steward"]  # never what is no role of catalyst's
    assert schema_check.problems(entry, schema_check.load("journal-entry")) == []
    _signs_as(who)
    assert main(["new", "ITEM", "--title", "Signed again", *FIELDS]) == 0
    assert journal_entries(project / ".criterion")[-1]["role_ids"] == []  # verified, and none held


def test_criterion_admin_is_recorded_only_where_they_administer(deployment):  # noqa: F811
    project, who = deployment
    dep = load(project)
    name = str((dep.pointer or {})["project_name"])
    for administers, want in (((), []), (("another",), []), ((name,), ["criterion-admin"])):
        _signs_as(who, "criterion-admin", administers=administers)
        provider.signer(dep)
        assert provider.recorded_roles(dep, "alice") == want


def test_nobody_verified_records_no_roles(deployment):  # noqa: F811
    project, who = deployment
    dep = load(project)
    assert provider.recorded_roles(dep, "alice") is None  # nobody signed in this process
    _signs_as(who, "contributor")
    provider.signer(dep)
    assert provider.recorded_roles(dep, "alice") == ["contributor"]
    assert provider.recorded_roles(dep, "bob") is None  # an entry of someone else's
    entry = {"timestamp": j.now(), "actor": "alice", "files": [], "via": "server"}
    j.write(dep, entry)
    assert "role_ids" not in entry  # a server's own


# --- the server's check ----------------------------------------------------------------------
def _claiming(monkeypatch, **fields) -> None:
    """The next pushes' journal entry records `fields` too."""
    import test_catalyst_serve_identity as t

    monkeypatch.setattr(t, "_entry", lambda *a: json.dumps({**json.loads(_entry(*a)), **fields}))


@pytest.mark.parametrize(
    ("fields", "refused"),
    [
        ({"role_ids": ["developer"]}, None),
        ({"role_ids": []}, None),
        ({"role_ids": ["developer", "catalyst-admin"]}, "it records catalyst-admin, which Carol"),
        ({"role_ids": ["criterion-admin"]}, "it records criterion-admin"),
        ({"role_ids": "developer"}, "not a list"),
        ({"roles": ["Developer"]}, None),
        ({"roles": ["Admin"]}, "it records catalyst-admin"),
        ({"roles": ["A role the push adds"]}, None),
    ],
)
def test_the_server_refuses_a_role_the_signer_does_not_hold(seeded, monkeypatch, fields, refused):  # noqa: F811
    app, _ = seeded
    from catalyst import corpus

    roles = [{"name": "Admin", "id": "catalyst-admin"}, {"name": "Developer", "id": "developer"}]
    monkeypatch.setattr(app, "loaded", lambda: (1, None, None))
    monkeypatch.setattr(corpus, "roles", lambda dep: roles)
    monkeypatch.setattr(app, "_check_grants", lambda user, entries: None)
    monkeypatch.setattr(app, "_check_table", lambda *a: None)  # there is no criterion here to read a table from
    _claiming(monkeypatch, **fields)
    ledger = _line("sub-carol", "Ca12Rl34", "carol")
    if refused is None:
        assert _push(app, _claims("sub-carol"), "carol", None, ledger)["seq"] == 2
        return
    with pytest.raises(serve.ServeError, match=refused):
        _push(app, _claims("sub-carol"), "carol", None, ledger)
    assert app.head()["seq"] == 1  # nothing applied


def test_an_approval_by_the_admin_of_another_criterion_is_not_refused(seeded, monkeypatch):  # noqa: F811
    """The provider's `criterion-admin` is among an approval's `roles`, whichever criterion it is for."""
    app, _ = seeded
    from catalyst import corpus

    monkeypatch.setattr(app, "loaded", lambda: (1, None, None))
    monkeypatch.setattr(corpus, "roles", lambda dep: [{"name": "Criterion Admin", "id": "criterion-admin"}])
    user = {"name": "Carol", "provider_roles": ["criterion-admin"], "administers": []}
    app.criterion = "this-one"
    app._check_roles(user, [{"roles": ["Criterion Admin"]}])
    with pytest.raises(serve.ServeError, match="criterion-admin"):
        app._check_roles(user, [{"role_ids": ["criterion-admin"]}])


# --- versions, on git ------------------------------------------------------------------------
def test_only_files_both_sides_changed_have_versions():
    found = {
        "a.md": ("1", "2", "3"),
        "added.md": (None, "2", "3"),
        "removed.md": ("1", None, "3"),
        "same.md": ("1", "2", "2"),
        f"{j.SHARDS}/ada@m/2026-12.jsonl": ("1", "2", "3"),
    }
    held = merge_record.versions(found)
    assert sorted(held) == [j.WC + p for p in ("a.md", "added.md", "removed.md")]
    assert held[j.WC + "added.md"] == {"base": None, "shared": "2", "incoming": "3"}
    assert merge_record.shas({"versions": held}) == {"1", "2", "3"}
    assert merge_record.shas({}) == set()


def _both_edit(world, ada: tuple[str, str], bob: tuple[str, str]) -> None:  # noqa: F811
    """Ada's edit is shared; Bob's is his own still."""
    _rewrite(load(world["ada"]), *ada, "ada")
    _rewrite(load(world["bob"]), *bob, "bob")
    shared.merge_topic(world, shared.push(world, "ada", "hers").branch)


def test_a_push_that_merged_a_file_records_its_three_versions(world):  # noqa: F811
    _both_edit(world, ("| Open |", "| Done |"), ("Text.", "Text by Bob."))
    shared.push(world, "bob", "his")
    root = load(world["bob"]).root
    entry = [e for e in journal_entries(root) if KEY in (e.get("versions") or {})][-1]
    held = _content(root, entry["versions"][KEY])
    assert "| Open |" in held["base"] and "Text by Bob" not in held["base"]
    assert "| Done |" in held["shared"] and "Text by Bob" not in held["shared"]
    assert "| Open |" in held["incoming"] and "Text by Bob" in held["incoming"]
    assert entry["files"] and "stopped" not in entry
    assert schema_check.problems(entry, schema_check.load("journal-entry")) == []


def test_a_stopped_push_is_journaled_once_and_leaves_a_clean_working_copy(world):  # noqa: F811
    _both_edit(world, ("Text.", "Text by Ada."), ("Text.", "Text by Bob."))
    root = load(world["bob"]).root
    for _ in range(2):  # tried again, the same versions meet
        with pytest.raises(cr.CriterionConflict, match="ITEM-000001"):
            shared.push(world, "bob", "his")
        assert len(_stops(root)) == 1
        assert shared.git(root, "status", "--porcelain") == ""  # a rebase by hand can start
    (entry,) = _stops(root)
    assert entry["action"] == "conflict" and entry["files"] == [] and entry["actor"] == "bob"
    assert entry["stopped"] == [KEY]
    held = _content(root, entry["versions"][KEY])
    assert "Text by Ada" in held["shared"] and "Text by Bob" in held["incoming"]
    assert schema_check.problems(entry, schema_check.load("journal-entry")) == []
    assert merge_record.shas(entry) <= j.pinned(root)
    assert [i for i in j.verify(load(world["bob"])) if i.level == "error"] == []
    # other versions, another entry
    _rewrite(load(world["bob"]), "Text by Bob.", "Text by Bob, again.", "bob")
    with pytest.raises(cr.CriterionConflict):
        shared.push(world, "bob", "his")
    assert len(_stops(root)) == 2


# --- versions, through a server ----------------------------------------------------------------
def test_a_stopped_push_through_a_server_is_journaled_and_reaches_the_others(machines, server, capsys):  # noqa: F811
    _edit(machines("bob"), "bob", "\nBob's note\n")
    assert main(["share", "push", "-m", "note", "--as", "bob", "--yes"]) == 0
    ada = machines("ada")
    _edit(ada, "ada", "\nAda's note\n")
    signer = {"name": "Ada", "git_username": "ada"}
    for _ in range(2):
        with pytest.raises(store.ShareError, match="nothing published"):
            store.share_for(load(ada)).push(signer, "note")
    with pytest.raises(store.ShareError, match="pull stopped"):
        store.share_for(load(ada)).pull(lambda: signer)
    root = load(ada).root
    (entry,) = _stops(root)
    held = _content(root, entry["versions"][KEY])
    assert "Bob's note" in held["shared"] and "Ada's note" in held["incoming"] and "note" not in held["base"]
    # Ada takes the shared version: her entry, and the versions it names, reach Bob
    item = root / ITEM
    item.write_text(held["shared"] + "\n", encoding="utf-8")
    share = store.share_for(load(ada))
    base = share.base()
    base["files"][ITEM] = entry["versions"][KEY]["shared"]
    share._save(base)
    _edit(ada, "ada", "\nBoth settled\n")
    share.push(signer, "settled")
    bob = machines("bob")
    assert main(["share", "pull"]) == 0
    other = load(bob).root
    assert _stops(other) == [entry] and _content(other, entry["versions"][KEY]) == held


def test_a_stop_nobody_can_sign_still_stops(machines):  # noqa: F811
    from catalyst.ids import IdError

    _edit(machines("bob"), "bob", "\nBob's note\n")
    assert main(["share", "push", "-m", "note", "--as", "bob", "--yes"]) == 0
    ada = machines("ada")
    _edit(ada, "ada", "\nAda's note\n")

    def nobody() -> dict:
        raise IdError("not logged in")

    for signer in (None, nobody):
        with pytest.raises(store.ShareError, match="pull stopped"):
            store.share_for(load(ada)).pull(signer)
    assert _stops(load(ada).root) == []


def test_a_pull_that_merged_records_the_three_versions(machines, monkeypatch):  # noqa: F811
    monkeypatch.setattr(derived, "sources", _with_steps(derived.sources))
    ada, bob = machines("ada"), machines("bob")
    _rewrite(load(bob), "Text.", "Text by Bob.", "bob")
    machines("ada")
    _rewrite(load(ada), "| Open |\n", "| Open |\n| **Steps** | `S-1` |\n", "ada")
    assert main(["share", "push", "-m", "hers", "--as", "ada", "--yes"]) == 0
    machines("bob")
    assert main(["share", "push", "-m", "his", "--as", "bob", "--yes"]) == 0
    root = load(bob).root
    (entry,) = [e for e in journal_entries(root) if KEY in (e.get("versions") or {})]
    held = _content(root, entry["versions"][KEY])
    assert "S-1" in held["shared"] and "Text by Bob" in held["incoming"] and "S-1" not in held["incoming"]
    assert "stopped" not in entry and "authors" in entry


# --- landings ----------------------------------------------------------------------------------
def _server_stops(app) -> list[dict]:
    return [e for _, e, _ in j.read(app.loaded()[1]) if e and e.get("stopped")]


def test_a_stopped_landing_is_journaled_once(repo, machines):  # noqa: F811
    app, bare, work = repo
    _signs(app)
    machines("bob")
    _note(Path.cwd(), "bob", "notes/shared.txt", "Bob's\n")  # no document: no case is opened for it
    _share("bob", "Bob's")
    (work / "notes").mkdir(exist_ok=True)
    (work / "notes" / "shared.txt").write_text("", encoding="utf-8")
    _admin_pushes(work, bare, "notes/shared.txt", lambda _: "an admin's\n")
    out = _lander(app).tick()
    (entry,) = _server_stops(app)
    path = j.WC + "notes/shared.txt"
    assert entry["action"] == "conflict" and entry["stopped"] == [path] and entry["via"] == "server"
    held = {k: app.blob(v) if v else None for k, v in entry["versions"][path].items()}
    assert held == {"base": None, "shared": b"an admin's\n", "incoming": b"Bob's\n"}
    assert schema_check.problems(entry, schema_check.load("journal-entry")) == []
    assert _lander(app).retry(out["conflicts"][0]["id"])
    assert _lander(app).tick()["conflicts"] and len(_server_stops(app)) == 1
