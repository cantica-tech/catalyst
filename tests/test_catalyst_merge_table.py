"""The merge table (`catalyst.merge_table`, ADR-000053, REQ-000145): declared by a module, changed by a criterion,
checked and shown; it settles no merge."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import schema_check
from catalyst import merge_table, module_audit
from catalyst.__main__ import main
from catalyst.deployment import load
from catalyst_fixtures import MODULE_YAML, make_project, write
from module_loader import load_module

ROOT = Path(__file__).resolve().parents[1]
ROLES = """
roles:
  - id: editor
    name: Text Editor
    actions: ["edit texts"]
  - id: author
    name: Text Author
    actions: ["/create"]
"""
MERGE = """
merge:
  ITEM:
    title: { decides: [editor], writes: [author] }
    fields:
      Targets: { decides: [editor] }
      Domain: { decides: [author] }
    sections:
      Description: { decides: [editor], writes: [author] }
"""


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A project whose module declares two roles and a merge table for one of its two types."""
    found = make_project(tmp_path)
    _module(found, MERGE)
    monkeypatch.chdir(found)
    return found


def _module(project, merge: str) -> Path:
    return write(project / ".criterion" / "modules" / "example-process" / "module.yaml", MODULE_YAML + ROLES + merge)


def _rules(project, *rules, **more) -> None:
    write(project / ".criterion" / "IAM" / "merge.json", json.dumps({"format": 1, "rules": list(rules), **more}))


def _line(project, prefix, part):
    return merge_table.line_for(merge_table.table(load(project)), prefix, part)


def test_a_modules_lines_are_in_force_and_the_kernel_holds_the_rest(project):
    line = _line(project, "ITEM", "title")
    assert (line.decides, line.writes, line.how, line.source) == (
        ("editor",),
        ("author",),
        "one",
        "module example-process",
    )
    assert _line(project, "ITEM", "field:Target").how == "list"  # it holds a list; its name compared loosely
    assert _line(project, "ITEM", "field:Status").how == "workflow"
    for prefix, part in (("ITEM", "section:Other"), ("ITEM", "after:title"), ("SUB", "title"), ("IAM", "file")):
        assert _line(project, prefix, part).decides == merge_table.ADMINS
    assert _line(project, "rule", "rule:br-AUTH-000001-x").decides == ("rule-steward",)
    assert merge_table.problems(load(project)) == []


def test_a_criterion_replaces_a_line_and_may_name_any_installed_role(project):
    _rules(
        project,
        {"type": "ITEM", "part": "title", "decides": ["author", "rule-steward"]},
        {"type": "SUB", "part": "*", "decides": ["editor"]},
        {"type": "rule", "part": "*", "decides": ["rule-steward", "editor"]},
    )
    assert merge_table.problems(load(project)) == []
    line = _line(project, "ITEM", "title")
    assert (line.decides, line.writes, line.source) == (("author", "rule-steward"), (), "IAM/merge.json")
    assert _line(project, "ITEM", "section:Description").source == "module example-process"
    assert _line(project, "SUB", "title").decides == ("editor",)
    assert _line(project, "rule", "rule:x").decides == ("rule-steward", "editor")


@pytest.mark.parametrize(
    ("rule", "said"),
    [
        ({"type": "NOPE", "part": "title", "decides": ["editor"]}, "not a declared type"),
        ({"type": "ITEM", "part": "title", "decides": ["ghost"]}, "'ghost' is not an installed role"),
        ({"type": "ITEM", "part": "field:Colour", "decides": ["editor"]}, "no such field"),
        ({"type": "ITEM", "part": "field:Status", "decides": ["editor"]}, "no role decides it"),
        ({"type": "ITEM", "part": "colour", "decides": ["editor"]}, "a part is"),
        ({"type": "ITEM", "part": "title", "decides": []}, "non-empty list"),
        ({"type": "ITEM", "part": "title", "decides": ["editor"], "writes": ["editor"]}, "both decides and writes"),
        ({"type": "ITEM", "part": "title", "decides": ["editor"], "how": "list"}, "holds a list"),
        ({"type": "ITEM", "part": "title", "decides": ["editor"], "who": 1}, "no key who"),
        ({"type": "IAM", "part": "*", "decides": ["editor"]}, "not a declared type"),  # never a criterion's to give
        ({"type": "rule", "part": "title", "decides": ["editor"]}, "decided whole"),
        ({"part": "title"}, "`type` and `part`"),
    ],
)
def test_a_criterions_line_at_fault_is_an_error_and_never_in_force(project, capsys, rule, said):
    before = merge_table.table(load(project))
    _rules(project, rule)
    dep = load(project)
    assert [said in p for p in merge_table.problems(dep)] == [True]
    if "Status" not in str(rule) and "Colour" not in str(rule) and rule.get("how") != "list":
        assert merge_table.table(dep) == before
    assert _line(project, "ITEM", "field:Status").how == "workflow"
    assert main(["check"]) == 1
    assert "merge table: " in capsys.readouterr().out


def test_a_part_named_twice_and_a_file_that_is_no_table_are_errors(project):
    line = {"type": "ITEM", "part": "field:Domain", "decides": ["editor"]}
    _rules(project, line, {**line, "part": "field:domain"})
    assert ["has a rule already" in p for p in merge_table.problems(load(project))] == [True]
    for text in ("{", "[]", '{"format": 2, "rules": []}', '{"format": 1, "rules": [], "x": 1}'):
        write(project / ".criterion" / "IAM" / "merge.json", text)
        assert len(merge_table.problems(load(project))) == 1
        assert _line(project, "ITEM", "title").decides == ("editor",)


@pytest.mark.parametrize(
    ("merge", "said"),
    [
        ("merge:\n  OTHER:\n    title: { decides: [editor] }\n", "OTHER is not a type of this module"),
        ("merge:\n  ITEM:\n    title: { decides: [rule-steward] }\n", "'rule-steward' is not a role of this module"),
        ("merge:\n  ITEM:\n    fields:\n      Colour: { decides: [editor] }\n", "no such field"),
        ("merge:\n  ITEM:\n    colour: { decides: [editor] }\n", "a part is"),
        ("merge:\n  ITEM: nothing\n", "a part is"),
        ("merge: nothing\n", "a map of entity types"),
    ],
)
def test_a_module_names_only_its_own_types_and_roles(project, merge, said):
    path = _module(project, "\n" + merge)
    assert any(said in p for p in merge_table.problems(load(project)))
    assert any(said in e for e in module_audit.audit(path.parent, ROOT / "framework" / "kernel", others=[]).errors)
    assert _line(project, "ITEM", "title").decides == merge_table.ADMINS


def test_a_module_without_a_table_leaves_everything_to_an_admin(project):
    _module(project, "")
    dep = load(project)
    assert merge_table.problems(dep) == [] and merge_table.warnings(dep) == []
    assert {"ITEM", "SUB"} <= set(merge_table.show(dep)["undeclared"])  # beside the kernel's own types


def test_a_section_the_template_lacks_is_a_warning(project):
    write(project / ".criterion" / "items" / "templates" / "TEMPLATE-ITEM-v1.md", "# T\n\n## Notes\n")
    dep = load(project)
    assert merge_table.problems(dep) == []
    assert ["no such section" in w for w in merge_table.warnings(dep)] == [True]


def test_the_command_shows_the_table(project, capsys):
    assert main(["merge", "table"]) == 0
    text = capsys.readouterr().out
    assert "it settles no merge yet" in text
    whole = next(line for line in text.splitlines() if line.startswith("Decided by an admin whole"))
    assert whole.endswith(", SUB") and "ITEM" not in whole
    assert "Cannot edit with this role alone (no /create): editor\n" in text
    assert main(["merge", "table", "ITEM", "--json"]) == 0
    found = json.loads(capsys.readouterr().out)
    schema = json.loads((ROOT / "spec" / "merge-table.schema.json").read_text(encoding="utf-8"))
    assert schema_check.problems(found, schema) == []
    assert {line["type"] for line in found["lines"]} == {"ITEM"} and found["cannot_edit"] == ["editor"]
    assert main(["merge", "table", "NOPE"]) == 1
    assert "not a declared type" in capsys.readouterr().err


def test_the_schemas_accept_what_is_declared(project):
    rule = {"type": "ITEM", "part": "section:Description", "decides": ["editor"], "how": "one"}
    schemas = ROOT / "framework" / "kernel" / "schemas"
    schema = json.loads((schemas / "merge.schema.json").read_text(encoding="utf-8"))
    assert schema_check.problems({"format": 1, "rules": [rule]}, schema) == []
    assert schema_check.problems({"format": 1, "rules": [{"type": "ITEM"}]}, schema) != []
    manifest = json.loads((schemas / "module-manifest.schema.json").read_text(encoding="utf-8"))
    loaded = load_module(module_dir=project / ".criterion" / "modules" / "example-process")
    assert loaded is not None
    assert schema_check.problems(loaded.merge, manifest["properties"]["merge"]) == []
