"""Where an admin turned the merge table on, `edit`, `link`, `unlink`, `rename` and `restore` ask it (REQ-000149): a
role that decides a part changes it, one that writes it proposes, and a part no line covers keeps its own rules."""

from __future__ import annotations

import itertools
import json

import pytest

import schema_check
from catalyst import check, inbox, merge_table, parts, provider
from catalyst.__main__ import main
from catalyst.corpus import load_corpus
from catalyst.deployment import load
from catalyst_fixtures import MODULE_YAML, journal_entries, write
from test_catalyst_edit import TEMPLATE
from test_catalyst_merge_table import ROLES
from test_catalyst_permissions import COC
from test_catalyst_proposals import ITEM, RULE, _file, project  # noqa: F401 (the fixture)

TABLE = """
merge:
  ITEM:
    title: { decides: [editor], writes: [author] }
    fields:
      Targets: { decides: [editor], writes: [author] }
    sections:
      Description: { decides: [editor], writes: [author] }
  SUB:
    fields:
      Item: { decides: [editor], writes: [author] }
"""
WORDING = ("--section", "Description=New wording.")


@pytest.fixture
def staffed(project, monkeypatch):  # noqa: F811
    """A criterion whose module declares `TABLE`; Ada is its admin; Bob, without a grant, holds the roles in `held`."""
    root = project / ".criterion"
    write(root / "modules" / "example-process" / "module.yaml", MODULE_YAML + ROLES + TABLE)
    write(root / "CODE-OF-CONDUCT.md", COC)
    people = {"Admin": (["*"], "full"), "Developer": ([], "none")}
    found = [{"name": name, "actions": can, "reconciliation": level} for name, (can, level) in people.items()]
    write(root / "IAM" / "roles" / "roles.json", json.dumps({"roles": found}))
    write(root / "items" / "templates" / "TEMPLATE-ITEM-v1.md", TEMPLATE)
    held: set[str] = set()
    monkeypatch.setattr(provider, "held_role_ids", lambda user, name: held if user["name"] == "Bob" else set())
    _grants(monkeypatch, [])
    return project, held


def _grants(monkeypatch, grants: list[str], level: str = "none") -> None:
    """Give Bob these grants and this reconciliation level, whatever the roles file says."""
    real = getattr(provider.signer, "real", provider.signer)

    def signer(dep, as_user=None, transport=None):
        user = real(dep, as_user, transport)
        return {**user, "grants": grants, "reconciliation": level} if user["name"] == "Bob" else user

    signer.real = real  # type: ignore[attr-defined]
    monkeypatch.setattr(provider, "signer", signer)


def _definition(app):
    """The file that defines the type SUB."""
    files = (app / ".criterion").rglob("*.yaml")
    return next(p for p in files if "id_prefix: SUB" in p.read_text(encoding="utf-8"))


def _on(capsys) -> None:
    assert main(["merge", "on", "--as", "ada", "--yes"]) == 0
    capsys.readouterr()


def _art(app, item=ITEM):
    return load_corpus(load(app)).artifacts[item][0]


def _run(capsys, *args) -> dict:
    """What a verb run by Bob prints, checked against its schema."""
    assert main([*args, "--as", "bob", "--json"]) == 0, capsys.readouterr().err
    done = json.loads(capsys.readouterr().out)
    assert schema_check.problems(done, schema_check.load("change")) == []
    return done


def _accept(capsys, case: str) -> None:
    assert main(["reconcile", case, "accept", "--as", "ada"]) == 0, capsys.readouterr().err
    capsys.readouterr()


def test_a_role_that_decides_a_part_changes_it_with_no_other_right(staffed, capsys):
    app, held = staffed
    held.add("editor")
    assert main(["edit", ITEM, *WORDING, "--as", "bob"]) == 1  # the table is off: the grant is needed
    assert "may not run" in capsys.readouterr().err
    _on(capsys)
    done = _run(capsys, "edit", ITEM, *WORDING)
    assert done["decided_as"] == ["editor"] and "proposal" not in done
    assert "New wording." in _art(app).file.read_text(encoding="utf-8")
    entry = journal_entries(app / ".criterion")[-1]
    assert entry["decided_as"] == ["editor"] and schema_check.problems(entry, schema_check.load("journal-entry")) == []


def test_a_role_that_writes_a_part_proposes_whatever_its_level(staffed, capsys):
    app, held = staffed
    held.add("author")
    _on(capsys)
    before = _art(app).file.read_text(encoding="utf-8")
    done = _run(capsys, "edit", ITEM, *WORDING)
    assert done["waits_for"] == {"section Description": ["editor"]} and "file" not in done
    assert _art(app).file.read_text(encoding="utf-8") == before
    assert main(["edit", ITEM, "--section", "Description=Again.", "--as", "bob"]) == 0
    assert "section Description: decided by editor" in capsys.readouterr().out
    _accept(capsys, done["proposal"])
    assert "New wording." in _art(app).file.read_text(encoding="utf-8")


def test_without_a_role_the_refusal_says_who_decides(staffed, capsys, monkeypatch):
    assert not staffed[1]
    _grants(monkeypatch, ["cmd:create"], "full")
    _on(capsys)
    for args in (["edit", ITEM, *WORDING], ["rename", ITEM, "--title", "Another name"]):
        assert main([*args, "--as", "bob"]) == 1
        assert "is decided by editor" in capsys.readouterr().err


def test_a_change_to_ones_own_entity_is_a_proposal_where_others_decide(staffed, capsys, monkeypatch):
    app, _ = staffed
    path = _art(app).file
    path.write_text(path.read_text(encoding="utf-8").replace("Ada Lovelace", "Bob"), encoding="utf-8")
    _on(capsys)
    assert main(["edit", ITEM, *WORDING, "--as", "bob"]) == 1  # no role: the grant is still needed
    assert "may not run" in capsys.readouterr().err
    _grants(monkeypatch, ["cmd:create"], "propose")
    assert _run(capsys, "edit", ITEM, *WORDING)["waits_for"] == {"section Description": ["editor"]}


def test_a_line_gives_a_right_on_its_part_only(staffed, capsys):
    """A role that decides one part does not carry another part along."""
    app, held = staffed
    held.add("editor")
    path = _art(app).file
    path.write_text(path.read_text(encoding="utf-8") + "\n## Remarks\n\nNone.\n", encoding="utf-8")
    _on(capsys)
    before = path.read_text(encoding="utf-8")
    smuggled = "--section=Description=New.\n\n## Remarks\n\nAlso this."
    for sections, said in (([*WORDING, "--section", "Remarks=Also this."], "section Remarks"), ([smuggled], ITEM)):
        assert main(["edit", ITEM, *sections, "--as", "bob"]) == 1
        assert f"may not edit {said}" in capsys.readouterr().err
    assert path.read_text(encoding="utf-8") == before


def test_a_title_is_changed_or_proposed_and_its_file_follows(staffed, capsys):
    app, held = staffed
    old = _art(app).file
    row = "| **Status** |"
    names = f"| **Name** | `first-item` |\n| **Filename** | `{old.name}` |\n{row}"
    old.write_text(old.read_text(encoding="utf-8").replace(row, names), encoding="utf-8")
    held.add("author")
    _on(capsys)
    errors = check.run(load(app)).errors
    done = _run(capsys, "rename", ITEM, "--title", "Another name")
    assert done["waits_for"] == {"title": ["editor"]} and old.exists()
    _accept(capsys, done["proposal"])
    now = _art(app)
    assert "Another name" in now.file.read_text(encoding="utf-8")
    assert now.file.name == "ITEM-000001-another-name.md" and not old.exists()
    held.clear()
    held.add("editor")
    assert _run(capsys, "rename", ITEM, "--title", "A third name")["decided_as"] == ["editor"]
    assert _art(app).file.name == "ITEM-000001-a-third-name.md"
    assert check.run(load(app)).errors == errors


def test_an_accepted_reference_is_cited_back(staffed, capsys):
    app, held = staffed
    optional = _definition(app)
    optional.write_text(optional.read_text(encoding="utf-8").replace("Item\n    kind: ref\n    required: true",
                                                                     "Item\n    kind: ref\n    required: false"))  # fmt: skip
    sub = next(i for i in load_corpus(load(app)).artifacts if i.startswith("SUB-"))
    held.add("author")
    fields = ["--field", f"Targets={RULE}", "--field", "Domain=AUTH"]
    assert main(["new", "ITEM", "--title", "Second", *fields, "--as", "ada", "--json"]) == 0
    second = json.loads(capsys.readouterr().out)["id"]
    _on(capsys)
    done = _run(capsys, "unlink", sub, "Item", ITEM)
    assert done["waits_for"] == {"field Item": ["editor"]} and sub in _art(app).get("Subs")
    _accept(capsys, done["proposal"])
    assert sub not in (_art(app).get("Subs") or "")
    _accept(capsys, _run(capsys, "link", sub, "Item", second)["proposal"])
    assert sub in _art(app, second).get("Subs")
    held.add("editor")
    assert _run(capsys, "unlink", sub, "Item", second)["decided_as"] == ["editor"]
    assert sub not in (_art(app, second).get("Subs") or "")


# --- who decides a proposal (FR-000639) ------------------------------------------
def _offered(app, capsys, tmp_path, *changes: tuple[str, str], item=ITEM, who="ada") -> str:
    """A proposal of `who` with these changes to the entity's file; its case."""
    text = _file(app, item).read_text(encoding="utf-8")
    for old, new in changes:
        assert old in text
        text = text.replace(old, new)
    source = write(tmp_path / "offer.md", text)
    assert main(["propose", item, "--from", str(source), "--as", who, "--json"]) == 0, capsys.readouterr().err
    found = json.loads(capsys.readouterr().out)
    assert schema_check.problems(found, schema_check.load("propose")) == []
    return found["case"]


DESCRIBED = ("Text.", "Clearer text.")


def test_who_decides_every_part_accepts_with_no_other_right(staffed, capsys, tmp_path, monkeypatch):
    app, held = staffed
    _on(capsys)
    case = _offered(app, capsys, tmp_path, DESCRIBED)
    _grants(monkeypatch, ["cmd:reconcile"], "full")
    for verb in ("accept", "reject"):  # a full level no longer decides what a role does
        assert main(["reconcile", case, verb, "--as", "bob"]) == 1
        assert "section Description is decided by editor" in capsys.readouterr().err
    _grants(monkeypatch, [])
    held.add("author")
    assert main(["reconcile", case, "accept", "--as", "bob"]) == 1  # writing is not deciding
    held.add("editor")
    capsys.readouterr()
    assert main(["reconcile", case, "accept", "--as", "bob"]) == 0, capsys.readouterr().err
    entry = journal_entries(app / ".criterion")[-1]
    assert entry["decided_as"] == ["editor"] and entry["proposed_by"]
    assert schema_check.problems(entry, schema_check.load("journal-entry")) == []
    assert "Clearer text." in _file(app).read_text(encoding="utf-8")
    assert "(editor)" in _art(app, case).get("Resolver")
    assert main(["reconcile", case, "close", "--as", "bob"]) == 0, capsys.readouterr().err


def test_a_part_no_line_covers_still_needs_the_level_and_the_grant(staffed, capsys, tmp_path, monkeypatch):
    app, held = staffed
    held.add("editor")
    _on(capsys)
    case = _offered(app, capsys, tmp_path, DESCRIBED, ("| `AUTH` |", "| `DATA` |"))
    assert main(["reconcile", case, "accept", "--as", "bob"]) == 1
    assert "may not run /reconcile" in capsys.readouterr().err
    _grants(monkeypatch, ["cmd:reconcile"], "propose")
    assert main(["reconcile", case, "accept", "--as", "bob"]) == 1
    assert "`full`" in capsys.readouterr().err
    _grants(monkeypatch, ["cmd:reconcile"], "full")
    assert main(["reconcile", case, "accept", "--as", "bob"]) == 0, capsys.readouterr().err


def test_what_is_landed_with_edits_is_decided_too(staffed, capsys, tmp_path):
    app, held = staffed
    held.add("editor")
    _on(capsys)
    case = _offered(app, capsys, tmp_path, DESCRIBED)
    text = _file(app).read_text(encoding="utf-8")
    more = write(tmp_path / "more.md", text.replace("| `AUTH` |", "| `DATA` |"))
    assert main(["reconcile", case, "accept-with-edits", "--from", str(more), "--as", "bob"]) == 1
    fine = write(tmp_path / "fine.md", text.replace("Text.", "Shorter."))
    assert main(["reconcile", case, "accept-with-edits", "--from", str(fine), "--as", "bob"]) == 0


def test_nobody_accepts_their_own_and_its_author_revises_it(staffed, capsys, tmp_path):
    app, held = staffed
    held.add("author")
    _on(capsys)
    case = _run(capsys, "edit", ITEM, *WORDING)["proposal"]
    again = write(tmp_path / "again.md", _file(app).read_text(encoding="utf-8").replace("Text.", "Revised."))
    assert main(["reconcile", case, "propose", "--from", str(again), "--as", "bob"]) == 0, capsys.readouterr().err
    held.add("editor")
    assert main(["reconcile", case, "accept", "--as", "bob"]) == 1
    assert "never accepts their own" in capsys.readouterr().err
    _accept(capsys, case)
    assert "Revised." in _file(app).read_text(encoding="utf-8")


def test_a_rule_is_decided_by_the_rule_steward(staffed, capsys, tmp_path, monkeypatch):
    app, held = staffed
    _on(capsys)
    text = _file(app, RULE).read_text(encoding="utf-8")
    case = _offered(app, capsys, tmp_path, (text, text + "\nMore.\n"), item=RULE)
    _grants(monkeypatch, ["cmd:reconcile"], "full")
    assert main(["reconcile", case, "accept", "--as", "bob"]) == 1
    assert "decided by rule-steward" in capsys.readouterr().err
    held.add("rule-steward")
    assert main(["reconcile", case, "accept", "--as", "bob"]) == 0, capsys.readouterr().err


def test_the_inbox_says_who_decides_and_what_is_yours(staffed, capsys, tmp_path):
    app, _ = staffed
    _offered(app, capsys, tmp_path, ("| `AUTH` |", "| `DATA` |"))
    dep = load(app)
    before = inbox.inbox(dep, load_corpus(dep))
    assert "decided_by" not in before["items"][-1]["evidence"]  # the table is off
    _on(capsys)
    case = _offered(app, capsys, tmp_path, DESCRIBED)

    def seen(held: set[str], *names: str) -> dict:
        found = inbox.inbox(dep, load_corpus(dep), None, {"held": held, "names": names})
        assert schema_check.problems(found, schema_check.load("inbox")) == []
        mine = [i for i in found["items"] if i["kind"] == "proposal"]
        assert (mine[0]["id"] == case) is ("editor" in held and not names)  # what is yours comes first
        text = inbox.render(found)
        assert ("yours to decide: section Description" in text) is ("editor" in held and not names)
        return next(i for i in mine if i["id"] == case)["evidence"]

    assert seen({"editor"})["yours"] and seen({"editor"})["decided_by"] == {"section Description": ["editor"]}
    assert not seen({"author"})["yours"]
    assert not seen({"editor"}, "ada")["yours"]  # their own proposal
    capsys.readouterr()
    assert main(["view", case, "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert schema_check.problems(shown, schema_check.load("view")) == []
    assert shown["proposal"]["decided_by"] == {"section Description": ["editor"]}


def test_an_older_version_is_restored_as_any_change(staffed, capsys, monkeypatch):
    held = staffed[1]
    for text in ("Earlier.", "Later."):
        assert main(["edit", ITEM, "--section", f"Description={text}", "--as", "ada"]) == 0
    _on(capsys)
    held.add("author")
    _grants(monkeypatch, ["cmd:journal-restore"])
    assert _run(capsys, "restore", ITEM, "--to", "#1")["waits_for"]
    held.add("editor")
    assert _run(capsys, "restore", ITEM, "--to", "#1")["decided_as"] == ["editor"]


def test_an_admins_change_is_made_and_a_line_nobody_agreed_to_gives_nothing(staffed, capsys):
    app, held = staffed
    held.add("editor")
    _on(capsys)
    assert main(["edit", ITEM, *WORDING, "--as", "ada"]) == 0
    assert "decided_as" not in journal_entries(app / ".criterion")[-1]
    path = app / ".criterion" / "modules" / "example-process" / "module.yaml"
    path.write_text(path.read_text().replace("Description: { decides: [editor]", "Description: { decides: [editor, x]"))
    capsys.readouterr()
    assert main(["edit", ITEM, "--section", "Description=Third.", "--as", "bob"]) == 1


def test_every_mix_of_parts_has_the_outcome_of_its_strictest():
    """Whatever the parts and the roles: each part touched is ruled on once, and no part is decided without a role
    of its line."""
    lines = [
        merge_table.Line("ITEM", part, (f"d{n}",), (f"w{n}",), merge_table.ONE, "x")
        for n, part in enumerate(("title", "field:A", "section:B"))
    ]
    names = ["title", "field:A", "section:B", "section:C"]
    roles = [f"{kind}{n}" for kind in "dw" for n in range(3)]
    for touched in itertools.chain.from_iterable(itertools.combinations(names, n) for n in range(5)):
        for held in itertools.chain.from_iterable(itertools.combinations(roles, n) for n in range(7)):
            said = merge_table.rule_on(lines, held, "ITEM", list(touched))
            assert sorted([*said.decided, *said.written, *said.barred, *said.free]) == sorted(touched)
            assert set(said.free) == set(touched) & {"section:C"}
            assert set(said.decided) == {p for n, p in enumerate(names[:3]) if p in touched and f"d{n}" in held}
            assert all(f"w{names.index(p)}" in held for p in said.written)


def test_the_parts_that_changed():
    text = "# T\n\n| Field | Value |\n|---|---|\n| **A** | 1 |\n\n## S\n\nOne.\n\n## U\n\nTwo.\n"
    assert parts.changed(text, text) == []
    assert parts.changed(text, text.replace("| 1 |", "| 2 |").replace("Two", "Three")) == ["field:A", "section:U"]
    assert parts.changed(text, text.replace("| **A** | 1 |\n", "| **A** | 1 |\n| **B** | x |\n")) == ["field:B"]
    assert parts.changed(text, text.replace("## U\n\nTwo.\n", "")) == ["section:U"]
    assert parts.changed(text, text.replace("| Field |", "| Row |")) == ["file"]
    assert parts.changed(text, text + "\n## S\n\nTwice.\n") == ["file"]
