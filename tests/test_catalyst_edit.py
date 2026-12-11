"""Writing verbs (roadmap R2 W2): new, status set, link — driven by the ETDs."""

import dataclasses
import datetime
import json

import pytest

from catalyst import edit
from catalyst.__main__ import main
from catalyst.corpus import load_corpus
from catalyst.deployment import load
from catalyst.validate import ERROR, validate
from catalyst_fixtures import USER, USERID, journal_entries, make_project, write

ITEM, SUB, RULE = f"ITEM-000001-{USERID}", f"SUB-000001-{USERID}", f"br-AUTH-000001-{USERID}"
TEMPLATE = """# `ITEM-NNNNNN` — <title>

| Field | Value |
|---|---|
| **ID** | `ITEM-NNNNNN-<userid>` |
| **Name** | short name |
| **Filename** | file name |
| **Status** | one of Open / Done |
| **Opened** | YYYY-MM-DD |
| **Targets** | rule IDs |
| **Domain** | domain code |
| **Subs** | SUB IDs |
| **Signed-off-by** | signer |

## Description

What the agent writes.
"""
SUB_TEMPLATE = """# `SUB-NNNNNN` — <title>

| Field | Value |
|---|---|
| **ID** | `SUB-NNNNNN-<userid>` |
| **Status** | Open |
| **Item** | ITEM ID |
| **Signed-off-by** | signer |
"""


def _project(tmp_path):
    project = make_project(tmp_path, git=True)
    write(project / ".criterion" / "items" / "templates" / "TEMPLATE-ITEM-v1.md", "old\n")
    write(project / ".criterion" / "items" / "templates" / "TEMPLATE-ITEM-v2.md", TEMPLATE)
    write(project / ".criterion" / "subs" / "templates" / "TEMPLATE-SUB-v1.md", SUB_TEMPLATE)
    return project


def _state(project):
    dep = load(project)
    return dep, load_corpus(dep)


def _signer(corpus):
    """The fixture's Admin as a verified signer: their grants are catalyst-users' (design 29), `cmd:*` for an Admin."""
    return {**corpus.users[0], "grants": ["cmd:*"]}


def test_new_fills_the_latest_template_signs_indexes_and_journals(tmp_path):
    project = _project(tmp_path)
    dep, corpus = _state(project)
    res = edit.new(
        dep,
        corpus,
        "items",
        "Second item",
        {"Targets": RULE, "Domain": "AUTH"},
        _signer(corpus),
        [],
        today=datetime.date(2026, 10, 8),
    )
    assert res.id == f"ITEM-000002-{USERID}" and res.file.name == "ITEM-000002-second-item.md"
    text = res.file.read_text(encoding="utf-8")
    for row in (
        f"| **ID** | `{res.id}` |",
        "| **Status** | Open |",
        "| **Opened** | 2026-10-08 |",
        f"| **Targets** | `{RULE}` |",
        f"| **Signed-off-by** | {USER} |",
        "| **Subs** | *(none yet)* |",
    ):
        assert row in text
    assert text.startswith(f"# `{res.id}` — Second item") and "## Description" in text
    assert res.id in (project / ".criterion" / "items" / "items.md").read_text(encoding="utf-8")
    last = journal_entries(project / ".criterion")[-1]
    assert last["artifact"] == res.id and last["action"] == "create" and last["targets"] == [RULE]
    dep, corpus = _state(project)
    assert not [f for f in validate(dep, corpus) if f.level == ERROR]


def test_new_keeps_back_references(tmp_path):
    project = _project(tmp_path)
    dep, corpus = _state(project)
    res = edit.new(dep, corpus, "SUB", "Another sub", {"Item": ITEM}, _signer(corpus), [])
    assert res.id in load_corpus(dep).artifacts[ITEM][0].get("Subs")
    assert len(res.touched) == 2


def test_new_refuses_missing_required_fields_and_unknown_references(tmp_path):
    dep, corpus = _state(_project(tmp_path))
    with pytest.raises(edit.EditError, match="--field Targets"):
        edit.new(dep, corpus, "ITEM", "x", {"Domain": "AUTH"}, _signer(corpus), [])
    with pytest.raises(edit.EditError, match="does not exist"):
        edit.new(dep, corpus, "ITEM", "x", {"Targets": "br-AUTH-000099-nope", "Domain": "AUTH"}, _signer(corpus), [])
    with pytest.raises(edit.EditError, match="no field"):
        edit.new(dep, corpus, "ITEM", "x", {"Colour": "blue"}, _signer(corpus), [])


def test_status_set_checks_values_and_refuses_reconciliation_cases(tmp_path):
    project = _project(tmp_path)
    dep, corpus = _state(project)
    edit.set_status(dep, corpus, ITEM, "Done", _signer(corpus), [])
    dep, corpus = _state(project)
    assert corpus.artifacts[ITEM][0].get("Status") == "Done"
    with pytest.raises(edit.EditError, match="not a Item status"):
        edit.set_status(dep, corpus, ITEM, "Bogus", _signer(corpus), [])
    edit.set_status(dep, corpus, ITEM, "Bogus", _signer(corpus), [], force=True)
    recon = corpus.artifacts[ITEM][0]
    recon.prefix = "RECON"
    with pytest.raises(edit.EditError, match="/reconcile"):
        edit.set_status(dep, corpus, ITEM, "Open", _signer(corpus), [])


def test_link_adds_ids_once_and_writes_the_back_reference(tmp_path):
    project = _project(tmp_path)
    dep, corpus = _state(project)
    sub = edit.new(dep, corpus, "SUB", "Loose sub", {"Item": ITEM}, _signer(corpus), [])
    dep, corpus = _state(project)
    with pytest.raises(edit.EditError, match="already cites"):
        edit.link(dep, corpus, ITEM, "Subs", [sub.id], _signer(corpus), [])
    other = edit.new(dep, corpus, "ITEM", "Other", {"Targets": RULE, "Domain": "AUTH"}, _signer(corpus), [])
    dep, corpus = _state(project)
    with pytest.raises(edit.EditError, match="takes one ID"):
        edit.link(dep, corpus, sub.id, "Item", [other.id], _signer(corpus), [])
    third = edit.new(dep, corpus, "SUB", "Third sub", {"Item": other.id}, _signer(corpus), [])
    dep, corpus = _state(project)
    edit.link(dep, corpus, ITEM, "Subs", [third.id], _signer(corpus), [])
    dep, corpus = _state(project)
    assert third.id in corpus.artifacts[ITEM][0].get("Subs")
    with pytest.raises(edit.EditError, match="not a reference"):
        edit.link(dep, corpus, ITEM, "Status", ["x"], _signer(corpus), [])


def test_unlink_drops_the_ids_and_their_back_references(tmp_path, monkeypatch):
    project = _project(tmp_path)
    dep, corpus = _state(project)
    first = edit.new(dep, corpus, "SUB", "First sub", {"Item": ITEM}, _signer(corpus), [])
    dep, corpus = _state(project)
    with pytest.raises(edit.EditError, match="is required"):
        edit.unlink(dep, corpus, first.id, "Item", [ITEM], _signer(corpus), [])
    with pytest.raises(edit.EditError, match="does not cite"):
        edit.unlink(dep, corpus, first.id, "Item", [SUB], _signer(corpus), [])
    with pytest.raises(edit.EditError, match="not a reference"):
        edit.unlink(dep, corpus, ITEM, "Status", ["x"], _signer(corpus), [])
    with pytest.raises(edit.EditError, match="derived"):
        edit.unlink(dep, corpus, ITEM, "Subs", [first.id], _signer(corpus), [])
    field_def = edit.field_def  # an optional reference: emptied, and its back-reference dropped
    monkeypatch.setattr(edit, "field_def", lambda etd, name: dataclasses.replace(field_def(etd, name), required=False))
    res = edit.unlink(dep, corpus, first.id, "Item", [ITEM], _signer(corpus), [])
    dep, corpus = _state(project)
    assert corpus.artifacts[first.id][0].get("Item") == edit.NONE_YET
    assert first.id not in edit.ref_values(corpus.artifacts[ITEM][0].get("Subs") or "")
    assert corpus.artifacts[ITEM][0].file in res.touched
    entry = journal_entries(dep.root)[-1]
    assert (entry["command"], entry["artifact"]) == ("catalyst unlink", first.id)


def test_unlink_keeps_the_other_ids_of_a_list(tmp_path, capsys):
    project = _project(tmp_path)
    other = f"br-AUTH-000002-{USERID}"
    doc = project / ".criterion" / "rules" / "business" / "br-business-rules.md"
    doc.write_text(
        doc.read_text("utf-8").replace("## Linked", f"### `{other}` Logout flow\n\n**Status:** ✅\n\n## Linked"),
        "utf-8",
    )
    dep, corpus = _state(project)
    edit.link(dep, corpus, ITEM, "Targets", [other], _signer(corpus), [])
    assert main(["--project", str(project), "unlink", ITEM, "Targets", other, "--intent", "cited by mistake"]) == 0
    assert ITEM in capsys.readouterr().out
    dep, corpus = _state(project)
    assert edit.ref_values(corpus.artifacts[ITEM][0].get("Targets")) == [RULE]


def test_the_cli_creates_and_reports(tmp_path, capsys):
    project = _project(tmp_path)
    assert (
        main(
            [
                "--project",
                str(project),
                "new",
                "ITEM",
                "--title",
                "From the CLI",
                "--field",
                f"Targets={RULE}",
                "--field",
                "Domain=AUTH",
                "--json",
            ]
        )
        == 0
    )
    created = json.loads(capsys.readouterr().out)["id"]
    assert main(["--project", str(project), "status", "set", created, "Done"]) == 0
    assert main(["--project", str(project), "new", "ITEM", "--title", "x"]) == 1
    assert "--field Targets" in capsys.readouterr().err


def test_a_back_reference_row_an_older_artifact_lacks_is_added(tmp_path):
    project = _project(tmp_path)
    item = project / ".criterion" / "items" / "ITEM-000001-first-item.md"
    text = item.read_text(encoding="utf-8")
    item.write_text("\n".join(l for l in text.split("\n") if "**Subs**" not in l), encoding="utf-8")
    dep, corpus = _state(project)
    res = edit.new(dep, corpus, "SUB", "Late sub", {"Item": ITEM}, _signer(corpus), [])
    assert f"| **Subs** | `{res.id}` |" in item.read_text(encoding="utf-8")


def test_a_slug_never_ends_in_a_bare_number():
    # INV-7 reads a name ending in "-<digits>" as a bare ID
    assert edit.slug("Fewer slash commands, the old names kept as aliases (R2, ADR-020)") == (
        "fewer-slash-commands-the-old-names-kept-as-aliases-r2-adr"
    )
    assert edit.slug("Upgrade to Python 3 11") == "upgrade-to-python"
    assert edit.slug("2026") == "item"


def test_rename_moves_the_file_and_its_fields_never_the_id(tmp_path, capsys):
    project = _project(tmp_path)
    dep, corpus = _state(project)
    res = edit.new(dep, corpus, "items", "First draft 2", {"Targets": RULE, "Domain": "AUTH"}, _signer(corpus), [])
    assert res.file.name == f"{res.id.rsplit('-', 1)[0]}-first-draft.md"  # never a bare number at the end
    assert main(["--project", str(project), "rename", res.id, "--title", "The export drops a row"]) == 0
    capsys.readouterr()
    moved = res.file.parent / f"{res.id.rsplit('-', 1)[0]}-the-export-drops-a-row.md"
    assert not res.file.exists() and moved.is_file()
    text = moved.read_text(encoding="utf-8")
    assert text.startswith(f"# `{res.id}` — The export drops a row")
    assert "| **Name** | `the-export-drops-a-row` |" in text and f"| **Filename** | `{moved.name}` |" in text
    assert moved.name in (project / ".criterion" / "items" / "items.md").read_text(encoding="utf-8")
    last = journal_entries(project / ".criterion")[-1]
    assert last["artifact"] == res.id and last["action"] == "update"
    assert {f["path"].rsplit("/", 1)[-1] for f in last["files"]} >= {res.file.name, moved.name}
    dep, corpus = _state(project)
    assert not [f for f in validate(dep, corpus) if f.level == ERROR]
    assert main(["--project", str(project), "rename", "ITEM-999999", "--title", "x"]) == 1


def test_a_reference_may_cite_an_entity_stored_as_a_table_row(tmp_path):
    """BUG-000020: a roadmap's `RM-` rows are entities a feature cites; `new` and `link` accept them."""
    from module_loader import FieldDefinition

    dep, corpus = _state(_project(tmp_path))
    roadmap = FieldDefinition(name="Roadmap", kind="ref", required=False, target_type="RM")
    corpus.row_items["RM"] = {f"RM-000001-{USERID}"}
    edit._check_refs(dep, corpus, roadmap, [f"RM-000001-{USERID}"])
    with pytest.raises(edit.EditError, match="does not exist"):
        edit._check_refs(dep, corpus, roadmap, [f"RM-000002-{USERID}"])


def test_an_optional_field_not_given_is_empty_not_the_templates_hint(tmp_path):
    """BUG-000022: `new` left an optional field's template hint in place, which `check` then warned about."""
    project = _project(tmp_path)
    schema = project / ".criterion" / "modules" / "example-process" / "schemas" / "item.yaml"
    schema.write_text(
        schema.read_text(encoding="utf-8").replace(
            "  - name: Subs\n",
            "  - name: Priority\n    kind: enum\n    required: false\n    allowed_values:\n      - High\n"
            "      - Low\n  - name: Subs\n",
        ),
        encoding="utf-8",
    )
    template = project / ".criterion" / "items" / "templates" / "TEMPLATE-ITEM-v2.md"
    template.write_text(
        template.read_text(encoding="utf-8").replace(
            "| **Status** |", "| **Priority** | High / Low — how urgent |\n| **Status** |", 1
        ),
        encoding="utf-8",
    )
    dep, corpus = _state(project)
    res = edit.new(
        dep, corpus, "ITEM", "Next", {"Targets": f"br-AUTH-000001-{USERID}", "Domain": "AUTH"}, _signer(corpus), []
    )
    text = res.file.read_text(encoding="utf-8")
    assert "| **Priority** | *(none yet)* |" in text and "how urgent" not in text
    assert not [f for f in validate(load(project), load_corpus(load(project))) if f.code == "enum-value"]


def test_new_leaves_out_an_index_another_writer_already_journaled(tmp_path, monkeypatch):
    """BUG-000082: another writer regenerated and journaled the index first; the entity is still journaled."""
    from catalyst import indexes, journal

    project = _project(tmp_path)
    dep, corpus = _state(project)
    real = indexes.regenerate

    def regenerate_then_journaled_by_another(dep, corpus):
        changes = real(dep, corpus)
        journal.append(
            dep,
            journal.AppendRequest(
                command="catalyst new",
                action="update",
                artifact="indexes",
                targets=[],
                intent=["another session's write regenerated the index first"],
                files=[str(c.path) for c in changes],
                actor=USER,
            ),
        )
        return changes

    monkeypatch.setattr(indexes, "regenerate", regenerate_then_journaled_by_another)
    res = edit.new(dep, corpus, "SUB", "Another sub", {"Item": ITEM}, _signer(corpus), [])
    last = journal_entries(project / ".criterion")[-1]
    assert last["artifact"] == res.id
    paths = [f["path"] for f in last["files"]]
    assert any(res.file.name in p for p in paths) and not any(p.endswith("subs.md") for p in paths)
    dep, corpus = _state(project)
    assert not [f for f in validate(dep, corpus) if f.level == ERROR]


def test_a_refused_journal_entry_leaves_nothing_written(tmp_path, monkeypatch):
    """BUG-000082: a writing verb whose entry is refused restores what it wrote, the new file and the back-reference."""
    from catalyst import journal

    project = _project(tmp_path)
    dep, corpus = _state(project)
    item = corpus.artifacts[ITEM][0].file
    before = {p: p.read_bytes() for p in (project / ".criterion").rglob("*.md")}

    def refused(dep, req):
        raise journal.JournalError("refused")

    monkeypatch.setattr(journal, "append", refused)
    with pytest.raises(journal.JournalError):
        edit.new(dep, corpus, "SUB", "Another sub", {"Item": ITEM}, _signer(corpus), [])
    after = {p: p.read_bytes() for p in (project / ".criterion").rglob("*.md")}
    assert after == before and item.read_bytes() == before[item]
