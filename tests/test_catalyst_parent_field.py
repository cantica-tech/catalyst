"""A type's `parent_field` (REQ-000136, STEP-000180): the reference field whose first target its entities are shown
under when it is not the grounding field. Read from ETD files and `module.yaml`, served in the type view, and checked:
`catalyst check` reports one that names no field of the type, or a field that is not a reference."""

from __future__ import annotations

from catalyst import views
from catalyst.corpus import load_corpus
from catalyst.deployment import load
from catalyst.workflows import definition_problems
from catalyst_fixtures import make_project, write
from module_loader import parse_etd_dict, v3_entity


def _with_parent_field(tmp_path, value: str):
    project = make_project(tmp_path, git=True)
    sub = project / ".criterion" / "modules" / "example-process" / "schemas" / "sub.yaml"
    write(
        sub,
        sub.read_text(encoding="utf-8").replace(
            "grounding_field: Item\n", f"grounding_field: Item\nparent_field: {value}\n"
        ),
    )
    return load(project)


def test_parent_field_is_read_from_an_etd_and_from_module_yaml():
    assert parse_etd_dict({"id_prefix": "T", "parent_field": "Functional requirements"}).parent_field == (
        "Functional requirements"
    )
    assert parse_etd_dict({"id_prefix": "T"}).parent_field is None
    etd = v3_entity(
        "TEST",
        {
            "name": "Test",
            "grounding": "required",
            "grounding_field": "Targets",
            "parent_field": "Functional requirements",
            "fields": {
                "Targets": {"kind": "ref-list", "to": "rule"},
                "Functional requirements": {"kind": "ref-list", "to": "FR"},
            },
            "states": ["Draft", "Passing"],
        },
    )
    assert etd.parent_field == "Functional requirements"


def test_parent_field_is_served_in_the_type_view(tmp_path):
    dep = _with_parent_field(tmp_path, "Item")
    types = views.graph(dep, load_corpus(dep))["types"]
    assert types["SUB"]["parent_field"] == "Item"
    assert types["ITEM"]["parent_field"] is None


def test_a_reference_parent_field_is_accepted(tmp_path):
    assert not [p for p in definition_problems(_with_parent_field(tmp_path, "Item")) if "parent_field" in p]


def test_a_parent_field_naming_no_field_or_no_reference_is_reported(tmp_path):
    found = definition_problems(_with_parent_field(tmp_path / "a", "Whole"))
    assert "SUB: `parent_field` names `Whole`, which is not one of its fields" in found
    found = definition_problems(_with_parent_field(tmp_path / "b", "Status"))
    assert "SUB: `parent_field` names `Status`, a field of kind `enum`, not a reference" in found
