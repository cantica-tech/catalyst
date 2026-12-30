"""`catalyst query` (REQ-000151): what it selects (FR-000643, TEST-000632), what it prints (FR-000644, TEST-000633)
and what it refuses (FR-000645, TEST-000634)."""

from __future__ import annotations

import json

import pytest

import schema_check
from catalyst import conditions, gates
from catalyst.__main__ import main
from catalyst_fixtures import MODULE_YAML, USER, USERID, artifact, make_project, write
from test_catalyst_gates import GATES, _iam
from test_catalyst_pr_gates import DEFAULTS

RULES = [f"br-AUTH-000001-{USERID}", f"br-AUTH-000002-{USERID}", f"br-BILL-000001-{USERID}"]
FIELDS = """  - name: Level
    kind: enum
    allowed_values: [Low, Middle, High]
  - name: Owners
    kind: user-list
  - name: Size
    kind: text
"""


def _id(kind: str, n: int) -> str:
    return f"{kind}-{n:06d}-{USERID}"


@pytest.fixture
def project(tmp_path):
    """Three items (two domains, one with two rules, one with nothing optional set) and two subs."""
    project = make_project(tmp_path)
    root = project / ".criterion"
    schemas = root / "modules" / "example-process" / "schemas"
    text = (schemas / "item.yaml").read_text(encoding="utf-8")
    write(schemas / "item.yaml", text.replace("  - name: Subs\n", FIELDS + "  - name: Subs\n"))
    write(root / "modules" / "example-process" / "module.yaml", MODULE_YAML + DEFAULTS)
    rules = "".join(f"### `{r}` Rule {n}\n\n**Status:** ✅\n\n" for n, r in enumerate(RULES, 1))
    write(root / "rules" / "business" / "br-business-rules.md", f"# Business rules\n\n{rules}")
    with (root / "rules" / "domains" / "domains.md").open("a", encoding="utf-8") as f:
        f.write("| [`BILL`](br-BILL-billing.md) | rules/business/br-business-rules.md | 2026-01-01 |\n")
    items = [
        (1, "Open", RULES[:1], "AUTH", {"Level": "High", "Owners": "Ada, Bob", "Size": "12", "Opened": "2026-01-05"}),
        (2, "Done", RULES[1:], "BILL", {"Level": "Low", "Owners": "Bob", "Size": "7", "Opened": "2026-03-01"}),
        (3, "Open", RULES[2:], "BILL", {"Level": "*(none yet)*", "Opened": "2026-02-01"}),
    ]
    for n, status, targets, domain, more in items:
        subs = {1: [1], 2: [2]}.get(n, [])
        fields = {
            "ID": f"`{_id('ITEM', n)}`",
            "Status": status,
            "Targets": ", ".join(f"`{t}`" for t in targets),
            "Domain": f"`{domain}`",
            "Subs": ", ".join(f"`{_id('SUB', s)}`" for s in subs) or "*(none yet)*",
            "Signed-off-by": USER,
            **more,
        }
        name = "ITEM-000001-first-item.md" if n == 1 else f"ITEM-{n:06d}-item.md"
        write(root / "items" / name, artifact(_id("ITEM", n), f"Item {n}", fields))
    second = {"ID": f"`{_id('SUB', 2)}`", "Status": "Done", "Item": f"`{_id('ITEM', 2)}`", "Signed-off-by": USER}
    write(root / "subs" / "SUB-000002-second-sub.md", artifact(_id("SUB", 2), "Second sub", second))
    return project


def _run(project, capsys, *argv) -> tuple[int, str, str]:
    capsys.readouterr()
    code = main(["--project", str(project), "query", *argv])
    said = capsys.readouterr()
    return code, said.out, said.err


def _json(project, capsys, *argv) -> dict:
    code, out, err = _run(project, capsys, *argv, "--json")
    assert code == 0, err
    payload = json.loads(out)
    assert schema_check.problems(payload, schema_check.load("query")) == []
    return payload


def _found(project, capsys, source, *where) -> list[int]:
    """The numbers of the items found, short: `ITEM-000002-…` is 2."""
    argv = [a for w in where for a in ("--where", w)]
    return [int(i["id"].split("-")[-2]) for i in _json(project, capsys, source, *argv)["items"]]


# --- what it selects ----------------------------------------------------------------
@pytest.mark.parametrize(
    ("where", "found"),
    [
        (["Status is Open"], [1, 3]),
        (["Status is not Open"], [2]),
        (["status in Open, Done"], [1, 2, 3]),
        (["Status not in Done"], [1, 3]),
        (["Status at least Done"], [2]),
        (["Level at least Middle"], [1]),  # an unset level is not at least anything
        (["Level at most Middle"], [2]),
        (["Level is set"], [1, 2]),
        (["Level is empty"], [3]),
        (["Level is not High"], [2, 3]),
        (["Size at least 8"], [1]),  # as numbers: "7" is not above "12"
        (["Opened at least 2026-02-01"], [2, 3]),  # a field items carry and the type does not declare
        (["title is Item 2"], [2]),
        (["Status is Open", "Domain is BILL"], [3]),
        # several values in one field
        (["Owners is Bob"], [1, 2]),
        (["Owners is not Ada"], [2, 3]),
        ([f"Targets is {RULES[2]}"], [2, 3]),
        ([f"Targets in {RULES[0]}, {RULES[1]}"], [1, 2]),
        ([f"Targets not in {RULES[2]}"], [1]),
        (["Targets is br-AUTH-000002"], [2]),  # a short ID
        (["id is ITEM-000002"], [2]),
        # one link away
        (["Targets.domain is BILL"], [2, 3]),
        (["Targets.domain is not AUTH"], [3]),
        (["Subs.Status is Done"], [2]),
        (["Subs.Status is not Done"], [1, 3]),
        (["Subs.title is set"], [1, 2]),
        ([], [1, 2, 3]),
    ],
    ids=lambda v: " and ".join(v) if v and isinstance(v[0], str) else None,
)
def test_each_condition_finds_its_items(project, capsys, where, found):
    assert _found(project, capsys, "ITEM", *where) == found


@pytest.mark.parametrize("name", ["ITEM", "item", "Items", "items"])
def test_a_type_is_named_by_its_prefix_name_or_folder(project, capsys, name):
    assert _json(project, capsys, name)["source"] == "ITEM"


def test_a_reference_leads_to_the_item_it_cites(project, capsys):
    assert _found(project, capsys, "SUB", "Item.Domain is BILL") == [2]


def test_rules_are_a_source(project, capsys):
    assert _found(project, capsys, "rule", "domain is AUTH", "retired is false") == [1, 2]
    asked = _json(project, capsys, "rule", "--where", "domain is BILL", "--select", "id,title,domain,strength,retired")
    assert asked["items"] == [
        {"id": RULES[2], "title": "Rule 3", "domain": "BILL", "strength": "must", "retired": False}
    ]


def test_gates_are_a_source(project, capsys):
    _iam(project, GATES)
    asked = _json(project, capsys, "gates", "--where", "kind in approval, propose")
    assert asked["items"] == [
        {"id": "auth-rules", "kind": "approval", "source": "project"},
        {"id": "item-done", "kind": "approval", "source": "project"},
        {"id": "item-done", "kind": "propose", "source": "module:example-process"},
    ]


def test_nothing_is_written(project, capsys):
    def files():
        return {p: p.read_bytes() for p in (project / ".criterion").rglob("*") if p.is_file()}

    before = files()
    for source in ("ITEM", "rule", "gates"):
        assert _run(project, capsys, source)[0] == 0
    assert files() == before


@pytest.mark.parametrize(
    ("text", "value", "held"),
    [
        ("F is a", "a", True),
        ("F is a", "", False),
        ("F is not a", "", True),
        ("F in a, b", "b", True),
        ("F not in a, b", "", True),
        ("F at least 3", "", False),
        ("F at least 3", "x", False),
        ("F at most 2026-01-02", "2026-01-01", True),
        ("F is empty", "", True),
        ("F is set", "", False),
    ],
)
def test_a_single_value_is_compared_as_gates_and_guards_always_did(text, value, held):
    assert conditions.meets(conditions.parse(text), [value], []) is held


# --- what it prints -----------------------------------------------------------------
def test_by_default_an_item_is_its_id_its_status_and_its_title(project, capsys):
    code, out, _ = _run(project, capsys, "ITEM", "--where", "Domain is BILL")
    assert code == 0 and out.splitlines() == [
        f"{_id('ITEM', 2)}  Done  Item 2",
        f"{_id('ITEM', 3)}  Open  Item 3",
        "2 item(s)",
    ]


def test_select_gives_the_fields_asked_for(project, capsys):
    argv = ("ITEM", "--select", "id, Level,Targets,Subs.Status")
    assert _json(project, capsys, *argv)["items"][1:] == [
        {"id": _id("ITEM", 2), "Level": "Low", "Targets": RULES[1:], "Subs.Status": ["Done"]},
        {"id": _id("ITEM", 3), "Level": None, "Targets": RULES[2:], "Subs.Status": []},
    ]
    assert _run(project, capsys, *argv)[1].splitlines()[2] == f"{_id('ITEM', 3)}  -  {RULES[2]}  -"


def test_count_by_counts_each_value_and_the_unset(project, capsys):
    asked = _json(project, capsys, "ITEM", "--count-by", "Level")
    assert asked["count_by"] == "Level" and "items" not in asked and asked["found"] == 3
    assert asked["counts"] == [{"value": v, "count": 1} for v in ("Low", "High", None)]  # the field's own order
    assert "     1  (unset)" in _run(project, capsys, "ITEM", "--count-by", "Level")[1].splitlines()
    several = _json(project, capsys, "ITEM", "--count-by", "Targets.domain")["counts"]
    assert several == [{"value": "AUTH", "count": 2}, {"value": "BILL", "count": 2}]  # item 2 counts under both


@pytest.mark.parametrize(("limit", "given", "last"), [(2, 2, "3 item(s), the first 2 shown"), (9, 3, "3 item(s)")])
def test_limit_gives_the_first_and_says_how_many_there_are(project, capsys, limit, given, last):
    asked = _json(project, capsys, "ITEM", "--limit", str(limit))
    assert (len(asked["items"]), asked["found"]) == (given, 3)
    assert _run(project, capsys, "ITEM", "--limit", str(limit))[1].splitlines()[-1] == last


@pytest.mark.parametrize("more", [["--select", "id"], ["--limit", "1"]], ids=lambda m: m[0])
def test_count_by_takes_neither_select_nor_limit(project, capsys, more):
    assert _run(project, capsys, "ITEM", "--count-by", "Status", *more)[:2] == (2, "")


def test_a_limit_below_one_is_refused(project, capsys):
    assert _run(project, capsys, "ITEM", "--limit", "0")[:2] == (2, "")


# --- what it refuses ----------------------------------------------------------------
@pytest.mark.parametrize(
    ("argv", "said"),
    [
        (["NOPE"], "SUB, "),
        (["user"], "no source 'user'"),
        (["ITEM", "--where", "Statuss is Open"], "no field `Statuss`: one of"),
        (["ITEM", "--where", "Status"], "is not a condition"),
        (["ITEM", "--where", "Status is Opened"], "is not a value of `Status` (Open, Done)"),
        (["ITEM", "--where", "title at least x"], "has no order"),
        (["ITEM", "--where", "Targets.nope is x"], "has no field `nope`"),
        (["ITEM", "--where", "Subs.Status is Nope"], "(Open, Done)"),
        (["ITEM", "--where", "Subs.Item.Status is Open"], "more than one link"),
        (["ITEM", "--where", "Level.Status is Open"], "`Level` cites nothing"),
        (["ITEM", "--where", "Targets is br-AUTH-000099"], "names no artifact, rule or domain"),
        (["ITEM", "--select", "id,Nope"], "no field `Nope`"),
        (["ITEM", "--select", "id,"], "an empty field name"),
        (["ITEM", "--count-by", "Nope"], "no field `Nope`"),
        (["ITEM", "--count-by", "Targets.nope"], "has no field `nope`"),
        (["gates", "--where", "kind is maybe"], "(approval, block, propose, landing)"),
    ],
    ids=lambda v: " ".join(v) if isinstance(v, list) else None,
)
def test_what_cannot_be_answered_is_refused_naming_what_is_allowed(project, capsys, argv, said):
    code, out, err = _run(project, capsys, *argv)
    assert (code, out) == (1, "") and said in err


def test_gates_are_refused_while_one_is_malformed(project, capsys):
    write(project / ".criterion" / gates.GATES, "{")
    code, out, err = _run(project, capsys, "gates")
    assert (code, out) == (1, "") and "cannot all be read" in err


def test_an_id_only_a_dangling_reference_cites_is_still_found(project, capsys):
    path = project / ".criterion" / "items" / "ITEM-000003-item.md"
    write(path, path.read_text(encoding="utf-8").replace(RULES[2], "br-GONE-000001"))
    assert _found(project, capsys, "ITEM", "Targets is br-GONE-000001") == [3]


def test_a_question_nothing_meets_is_answered(project, capsys):
    assert _run(project, capsys, "ITEM", "--where", "Status is Done", "--where", "Domain is AUTH")[:2] == (
        0,
        "(none)\n",
    )
    assert _json(project, capsys, "ITEM", "--where", "Status is Done", "--where", "Domain is AUTH")["items"] == []
