"""`catalyst brief <file>` (REQ-000142, fw-STRUCTURE-000041): what went wrong in a file before, from the journal and
the commits that changed it; and the two type keys behind it, `in_brief` and `brief_order`."""

from __future__ import annotations

import json
import os
import subprocess

import pytest

import schema_check
from catalyst import brief, views
from catalyst.__main__ import main
from catalyst.corpus import load_corpus
from catalyst.deployment import load
from catalyst.workflows import definition_problems
from catalyst_fixtures import USER, USERID, artifact, make_project, write
from module_loader import parse_etd_dict, v3_entity

FILE = "src/a.py"


def _id(n: int) -> str:
    return f"ITEM-{n:06d}-{USERID}"


def _declare(project, keys: str) -> None:
    """Add `keys` to the fixture's ITEM type, with a `Level` enum (High, Low) to rank by."""
    path = project / ".criterion" / "modules" / "example-process" / "schemas" / "item.yaml"
    text = path.read_text(encoding="utf-8").replace("grounding_field: Targets\n", f"grounding_field: Targets\n{keys}")
    level = "  - name: Level\n    kind: enum\n    required: false\n    allowed_values:\n      - High\n      - Low\n"
    write(path, text.replace("\nworkflow:", f"{level}\nworkflow:"))


def _item(project, n: int, level: str | None = None) -> str:
    fields = {"ID": f"`{_id(n)}`", "Status": "Done", "Targets": f"`br-AUTH-000001-{USERID}`", "Domain": "`AUTH`"}
    if level:
        fields["Level"] = level
    write(project / ".criterion" / "items" / f"ITEM-{n:06d}-x.md", artifact(_id(n), f"Item {n}", fields))
    return _id(n)


def _journal(project, day: str, path: str = FILE, **entry) -> None:
    """One entry that changed `path`, as a reader sees it (its chain is not what is tested)."""
    line = {"timestamp": f"{day}T10:00:00Z", "actor": USER, "targets": [], "intent": [], "artifact": None, **entry}
    line["files"] = [{"path": path}]
    with (project / ".criterion" / "development" / "journal.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(line) + "\n")


def _commit(project, message: str, day: str, path: str = FILE) -> None:
    target = project / path
    write(target, (target.read_text(encoding="utf-8") if target.exists() else "") + f"{message}\n")
    env = {**os.environ, "GIT_AUTHOR_DATE": f"{day}T10:00:00Z", "GIT_COMMITTER_DATE": f"{day}T10:00:00Z"}
    for args in (["add", path], ["commit", "-q", "-m", message]):
        subprocess.run(["git", *args], cwd=project, check=True, capture_output=True, env=env)


@pytest.fixture
def project(tmp_path, monkeypatch):
    """The fixture project, its ITEM type declared as the one a brief shows, with a source file no one broke yet."""
    project = make_project(tmp_path, git=True)
    _declare(project, "in_brief: true\nbrief_order: Level\n")
    _commit(project, "chore: start", "2026-01-01")
    monkeypatch.chdir(project)
    return project


def _ids(project, path: str = FILE, **kw) -> list[str]:
    dep = load(project)
    return [f["id"] for f in brief.brief(dep, load_corpus(dep), path, **kw)["failures"]]


def test_a_file_with_none_prints_nothing(project, capsys):
    assert main(["brief", FILE]) == 0
    out = capsys.readouterr()
    assert (out.out, out.err) == ("", "")


def test_every_source_ties_an_entity_to_the_file(project):
    ids = [_item(project, n) for n in range(2, 6)]
    _journal(project, "2026-02-02", targets=[ids[0]])
    _journal(project, "2026-02-03", artifact=ids[1])
    _journal(project, "2026-02-04", intent=[f"puts back what {ids[2]} broke"])
    _commit(project, "fix(ITEM-000005): a short ID", "2026-02-05")
    _journal(project, "2026-02-09", path="src/other.py", targets=[_item(project, 6)])
    assert _ids(project) == [ids[3], ids[2], ids[1], ids[0]]


def test_a_target_whose_grounding_is_inherited_brings_its_parent(project):
    _journal(project, "2026-02-02", targets=[f"SUB-000001-{USERID}"])
    assert _ids(project) == [_id(1)]


def test_an_id_of_no_entity_is_not_shown(project):
    _journal(project, "2026-02-02", intent="ITEM-000099, XITEM-000001, ITEM-0000011 and ITEM-000001-Zz9zZ9zZ")
    assert _ids(project) == []


def test_the_most_serious_come_first_then_the_most_recent(project, capsys):
    for n, level, day in ((2, "Low", "05"), (3, "High", "02"), (4, None, "09"), (5, "High", "03"), (6, "Odd", "08")):
        _journal(project, f"2026-02-{day}", targets=[_item(project, n, level)])
    assert _ids(project) == [_id(5), _id(3), _id(2), _id(4), _id(6)]
    assert main(["brief", FILE]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[1] == f"  {_id(5)}  Item 5  (High, Done, 2026-02-03)"
    assert len(lines) == 5 and lines[-1] == "  2 more: --all"
    assert main(["brief", FILE, "--all"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 6


def test_a_renamed_file_keeps_its_past(project):
    _item(project, 2)
    _commit(project, "fix: ITEM-000002", "2026-02-02")
    subprocess.run(["git", "mv", FILE, "src/b.py"], cwd=project, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "chore: rename"], cwd=project, check=True)
    assert _ids(project, "src/b.py") == [_id(2)]


def test_the_json_holds_to_its_schema_and_lists_every_one(project, capsys):
    for n in range(2, 7):
        _journal(project, "2026-02-02", targets=[_item(project, n)])
    _commit(project, f"fix: {_id(2)}", "2026-02-03")
    assert main(["brief", FILE, "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert schema_check.problems(payload, schema_check.load("brief")) == []
    assert (payload["path"], payload["types"], len(payload["failures"])) == (FILE, ["ITEM"], 5)
    assert payload["failures"][0]["found_in"] == ["journal", "commit"]


@pytest.mark.parametrize(
    ("args", "why"),
    [
        (["src"], "is a directory"),
        (["../elsewhere.py"], "is not in the project"),
        (["src/nope.py"], "no file src/nope.py"),
        ([FILE, "--type", "NOPE"], "no type `NOPE`"),
        ([FILE, "--type", "ITEM", "--order", "Nope"], "`Nope` is not one of its fields"),
        ([FILE, "--type", "ITEM", "--order", "Targets"], "not an enum"),
        ([FILE, "--order", "Level"], "give both"),
    ],
)
def test_what_cannot_be_answered_is_refused(project, capsys, args, why):
    assert main(["brief", *args]) == 1
    out = capsys.readouterr()
    assert out.out == "" and why in out.err


def test_what_cannot_be_read_is_never_silence(project, capsys):
    journal = project / ".criterion" / "development" / "journal.jsonl"
    write(journal, "{not json\n")
    assert main(["brief", FILE]) == 1
    assert "the journal cannot be read" in capsys.readouterr().err
    write(journal, "")
    write(project / ".git" / "HEAD", "ref: refs/heads/main\n")
    write(project / ".git" / "refs" / "heads" / "main", "0" * 39 + "1\n")  # a branch whose commit is gone
    assert main(["brief", FILE]) == 1
    assert "git cannot read the history" in capsys.readouterr().err


def test_a_project_without_git_is_read_from_its_journal(tmp_path):
    project = make_project(tmp_path)
    _declare(project, "in_brief: true\n")
    write(project / FILE, "x\n")
    _journal(project, "2026-02-02", targets=[_id(1)])
    assert _ids(project, str(project / FILE)) == [_id(1)]


def test_without_a_declared_type_it_says_so_and_type_names_one(tmp_path, monkeypatch, capsys):
    project = make_project(tmp_path, git=True)
    _commit(project, "fix: ITEM-000001", "2026-02-02")
    monkeypatch.chdir(project)
    assert main(["brief", FILE]) == 1
    assert "--type" in capsys.readouterr().err
    assert _ids(project, type_name="item", order="Status") == [_id(1)]


def test_the_keys_are_read_from_an_etd_and_from_module_yaml_and_served(project):
    etd = parse_etd_dict({"id_prefix": "T", "in_brief": True, "brief_order": "Level"})
    assert (etd.in_brief, etd.brief_order) == (True, "Level")
    plain = parse_etd_dict({"id_prefix": "T"})
    assert (plain.in_brief, plain.brief_order) == (False, None)
    spec = {
        "name": "T",
        "grounding": "none",
        "in_brief": True,
        "brief_order": "Level",
        "fields": {"Level": {"kind": "enum", "values": ["High", "Low"]}},
        "states": ["Open"],
    }
    v3 = v3_entity("T", spec)
    assert (v3.in_brief, v3.brief_order) == (True, "Level")
    dep = load(project)
    types = views.graph(dep, load_corpus(dep))["types"]
    assert (types["ITEM"]["in_brief"], types["ITEM"]["brief_order"]) == (True, "Level")
    assert (types["SUB"]["in_brief"], types["SUB"]["brief_order"]) == (False, None)


@pytest.mark.parametrize(
    ("keys", "problem"),
    [
        ("in_brief: true\nbrief_order: Level\n", None),
        ("in_brief: true\n", None),
        ("in_brief: true\nbrief_order: Nope\n", "ITEM: `brief_order`: `Nope` is not one of its fields"),
        ("in_brief: true\nbrief_order: Targets\n", "ITEM: `brief_order`: `Targets` is a field of kind `ref-list`"),
        ("brief_order: Level\n", "ITEM: `brief_order` without `in_brief: true`"),
    ],
)
def test_check_reports_a_brief_order_that_ranks_nothing(tmp_path, keys, problem):
    project = make_project(tmp_path)
    _declare(project, keys)
    found = [p for p in definition_problems(load(project)) if "brief" in p]
    assert [p.startswith(problem) for p in found] == [True] if problem else found == []
