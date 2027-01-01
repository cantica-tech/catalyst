"""Guards on entering a state (rr-META-021, REQ-000024): `status set`
refuses while a guard fails, `--force` overrides it (journaled), `check`
warns about an artifact already in a guarded state."""

from __future__ import annotations

import pytest

from catalyst.__main__ import main
from catalyst.corpus import load_corpus
from catalyst.deployment import load
from catalyst.guards import failures
from catalyst_fixtures import USERID, journal_entries, make_project, write

ITEM, SUB = f"ITEM-000001-{USERID}", f"SUB-000001-{USERID}"


@pytest.fixture
def guarded(tmp_path, monkeypatch, capsys):
    project = make_project(tmp_path, git=True)
    schemas = project / ".criterion" / "modules" / "example-process" / "schemas"
    item = schemas / "item.yaml"
    write(
        item,
        item.read_text(encoding="utf-8")
        + "  guards:\n    Done:\n      - nonempty: Subs\n      - children_closed: Subs\n      - section_written: Notes\n",
    )
    sub = schemas / "sub.yaml"
    write(sub, sub.read_text(encoding="utf-8") + "\nworkflow:\n  initial: Open\n  closed_states:\n    - Done\n")
    template = project / ".criterion" / "items" / "templates" / "TEMPLATE-ITEM-v1.md"
    write(template, "# `ITEM-NNNNNN` — {{title}}\n\n## Notes\n\nWhat was noticed.\n")
    item_file = project / ".criterion" / "items" / "ITEM-000001-first-item.md"
    write(item_file, item_file.read_text(encoding="utf-8") + "\n## Notes\n\nWhat was noticed.\n")
    monkeypatch.chdir(project)
    capsys.readouterr()
    return project, item_file


def _why(project):
    dep = load(project)
    corpus = load_corpus(dep)
    return failures(dep, corpus, corpus.artifacts[ITEM][0], "Done")


def test_each_guard_refuses_until_it_holds(guarded, capsys):
    project, item_file = guarded
    assert _why(project) == [f"{SUB} (in `Subs`) is Open, not closed", "`## Notes` is not written"]
    assert main(["status", "set", ITEM, "Done", "--as", "ada"]) == 1
    err = capsys.readouterr().err
    assert "cannot become Done" in err and "is not written" in err and "--force overrides" in err
    assert main(["status", "set", SUB, "Done", "--as", "ada"]) == 0
    item_file.write_text(
        item_file.read_text(encoding="utf-8").replace("What was noticed.", "Checked by hand."), encoding="utf-8"
    )
    assert _why(project) == []
    assert main(["status", "set", ITEM, "Done", "--as", "ada"]) == 0


def test_nonempty_and_force_is_journaled(guarded, capsys):
    project, item_file = guarded
    item_file.write_text(
        item_file.read_text(encoding="utf-8").replace(f"| **Subs** | `{SUB}` |", "| **Subs** | *(none yet)* |"),
        encoding="utf-8",
    )
    assert "`Subs` is empty" in _why(project)
    assert main(["status", "set", ITEM, "Done", "--as", "ada", "--force"]) == 0
    (entry,) = [e for e in journal_entries(project / ".criterion") if e["command"] == "/status"]
    assert entry["intent"][0] == f"{ITEM}: Open -> Done"
    assert entry["intent"][1].startswith("guards overridden with --force: `Subs` is empty")


def test_check_warns_about_work_already_past_a_guard(guarded, capsys):
    _, item_file = guarded
    item_file.write_text(
        item_file.read_text(encoding="utf-8").replace("| **Status** | Open |", "| **Status** | Done |"),
        encoding="utf-8",
    )
    capsys.readouterr()
    main(["validate"])
    out = capsys.readouterr().out
    assert "guard" in out and "is Done, but" in out


def test_view_and_graph_say_what_an_entity_page_shows(guarded):
    """The entity page reads its type's workflow from `graph` and an
    artifact's sections and next states from `view` (roadmap R6.7)."""
    from catalyst.views import graph, view

    project, _ = guarded
    dep = load(project)
    corpus = load_corpus(dep)
    shown = view(dep, corpus, ITEM)
    assert {"heading": "Notes", "text": "What was noticed."} in shown["sections"]
    done = next(n for n in shown["next"] if n["state"] == "Done")
    assert done["blocked_by"] == [f"{SUB} (in `Subs`) is Open, not closed", "`## Notes` is not written"]
    item_type = graph(dep, corpus)["types"]["ITEM"]
    assert item_type["guards"]["Done"][-1] == {"condition": "section_written", "argument": "Notes"}
    assert isinstance(item_type["transitions"], list) and isinstance(item_type["sections"], list)


# --- children_status --------------------------------------------------------


@pytest.fixture
def by_status(tmp_path, monkeypatch, capsys):
    """An ITEM type whose `Done` has the guard `children_status: <arg>`, over a SUB with two closed statuses."""

    def make(arg: str):
        project = make_project(tmp_path, git=True)
        schemas = project / ".criterion" / "modules" / "example-process" / "schemas"
        item, sub = schemas / "item.yaml", schemas / "sub.yaml"
        write(item, item.read_text(encoding="utf-8") + f'  guards:\n    Done:\n      - children_status: "{arg}"\n')
        write(
            sub,
            sub.read_text(encoding="utf-8")
            + "\nworkflow:\n  initial: Open\n  closed_states:\n    - Open\n    - Done\n",
        )
        monkeypatch.chdir(project)
        capsys.readouterr()
        return project

    return make


def test_children_status_refuses_a_closed_child_of_another_status(by_status, capsys):
    project = by_status("Subs / Done")
    assert _why(project) == [f"{SUB} (in `Subs`) is Open, not Done"]  # Open is closed here, and still refused
    assert main(["status", "set", ITEM, "Done", "--as", "ada"]) == 1
    assert "is Open, not Done" in capsys.readouterr().err
    assert main(["status", "set", SUB, "Done", "--as", "ada"]) == 0
    assert _why(project) == []
    assert main(["status", "set", ITEM, "Done", "--as", "ada"]) == 0


def test_children_status_takes_any_of_its_statuses_and_a_since(by_status):
    assert _why(by_status("Subs / Done, Open since 2026-01-01")) == []


@pytest.mark.parametrize(
    ("arg", "said"),
    [
        ("Subs", "`children_status: Subs` is not `<field> / <status>[, <status>]`"),
        ("Subs / Done,", "`children_status: Subs / Done,` is not `<field> / <status>[, <status>]`"),
        ("Sbus / Done", "`children_status` names `Sbus`, which is not one of its fields"),
        ("Status / Done", "`children_status` names `Status`, a field of kind `enum`, not a reference"),
        ("Subs / Done, Dnoe since 2026-01-01", "`children_status`: `Dnoe` is not a status of SUB"),
    ],
)
def test_children_status_that_names_nothing_real_is_reported(by_status, arg, said):
    from catalyst.workflows import definition_problems

    assert definition_problems(load(by_status(arg))) == [f"ITEM entering Done: {said}"]


# --- subsections_have and `since` (REQ-000135) ------------------------------

CHECKS = """
## Checks

### Check 1 — one

- **Description**: the first
- **Tests**:
  - [guards.test.py > first](tests/first.py)

### Check 2 — two

- **Description**: the second
- **Tests**: *(once the steps are done)*

## After

- **Tests**: `not/in/the/section.py`
"""


@pytest.fixture
def sectioned(tmp_path, monkeypatch, capsys):
    """An ITEM type whose `Done` needs every `### ` of `## Checks` to link its Tests, since `since`."""

    def make(since: str = ""):
        project = make_project(tmp_path, git=True)
        item = project / ".criterion" / "modules" / "example-process" / "schemas" / "item.yaml"
        write(
            item,
            item.read_text(encoding="utf-8")
            + f'  guards:\n    Done:\n      - subsections_have: "Checks / Tests{since}"\n',
        )
        item_file = project / ".criterion" / "items" / "ITEM-000001-first-item.md"
        write(item_file, item_file.read_text(encoding="utf-8") + CHECKS)
        monkeypatch.chdir(project)
        capsys.readouterr()
        return project, item_file

    return make


def test_subsections_have_names_each_subsection_without_a_link(sectioned, capsys):
    project, item_file = sectioned()
    assert _why(project) == ["`### Check 2 — two` (in `## Checks`) has no `Tests`"]
    assert main(["status", "set", ITEM, "Done", "--as", "ada"]) == 1
    assert "has no `Tests`" in capsys.readouterr().err
    item_file.write_text(
        item_file.read_text(encoding="utf-8").replace(
            "- **Tests**: *(once the steps are done)*",
            "- **Tests**: `tests/test_two.py::test_second` (passed 2026-12-09)",
        ),
        encoding="utf-8",
    )
    assert _why(project) == []
    assert main(["status", "set", ITEM, "Done", "--as", "ada"]) == 0


def test_subsections_have_passes_a_section_without_subsections_and_needs_the_item(sectioned):
    from catalyst.guards import _subsections_missing

    assert _subsections_missing("## Checks\n\nNo subsection here.\n", "Checks", "Tests") == []
    assert _subsections_missing("# T\n\nNo such section.\n", "Checks", "Tests") == []
    assert _subsections_missing("## Checks\n\n### A\n\n- **Description**: [x](y)\n", "Checks", "Tests") == ["### A"]
    nested = "## Checks\n\n### A\n\n- **Tests**:\n\n  - [x](y)\n- **Next**: z\n"
    assert _subsections_missing(nested, "Checks", "Tests") == []
    not_under = "## Checks\n\n### A\n\n- **Tests**:\n- **Next**: [x](y)\n"
    assert _subsections_missing(not_under, "Checks", "Tests") == ["### A"]


def _done_by_hand(item_file):
    item_file.write_text(
        item_file.read_text(encoding="utf-8").replace("| **Status** | Open |", "| **Status** | Done |"),
        encoding="utf-8",
    )


def _guard_warnings(capsys):
    capsys.readouterr()
    main(["validate"])
    return [line for line in capsys.readouterr().out.splitlines() if "has no `Tests`" in line]


def test_since_skips_in_check_what_entered_its_state_before_or_unjournaled(sectioned, capsys):
    _, item_file = sectioned(" since 2026-01-01")
    _done_by_hand(item_file)  # no journaled status change: predates the guard
    assert _guard_warnings(capsys) == []
    assert main(["status", "set", ITEM, "Open", "--as", "ada"]) == 0
    # a move made now applies the guard whatever its date
    assert main(["status", "set", ITEM, "Done", "--as", "ada"]) == 1
    assert main(["status", "set", ITEM, "Done", "--as", "ada", "--force"]) == 0
    assert len(_guard_warnings(capsys)) == 1  # entered Done today, after 2026-01-01


def test_since_a_later_date_spares_what_entered_before_it(sectioned, capsys):
    sectioned(" since 2999-01-01")
    assert main(["status", "set", ITEM, "Done", "--as", "ada", "--force"]) == 0
    assert _guard_warnings(capsys) == []


def test_a_malformed_guard_is_reported(tmp_path, monkeypatch, capsys):
    from catalyst.workflows import definition_problems

    project = make_project(tmp_path, git=True)
    item = project / ".criterion" / "modules" / "example-process" / "schemas" / "item.yaml"
    write(
        item,
        item.read_text(encoding="utf-8")
        + "  guards:\n    Done:\n      - subsections_have: Checks\n      - nonempty: Subs since 2026-13-40\n"
        + "      - written: Notes\n",
    )
    found = definition_problems(load(project))
    assert any("`subsections_have: Checks` is not `<section> / <label>`" in p for p in found)
    assert any("`since 2026-13-40` is not a date" in p for p in found)
    assert any("unknown guard `written`" in p for p in found)
