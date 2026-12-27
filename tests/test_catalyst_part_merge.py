"""Three versions of a file merged part by part (`catalyst.part_merge`, ADR-000053 phase 2)."""

from __future__ import annotations

import itertools
import random

import pytest

from catalyst import part_merge, parts
from catalyst.part_merge import CITED, ENTITY, RULES, Contested, merge

BASE = """# `REQ-000001-Ab3xR9pQ` — A title

| Field | Value |
|---|---|
| **ID** | `REQ-000001-Ab3xR9pQ` |
| **Status** | Draft |
| **Feature** | none |
| **Targets** | `br-AUTH-000001`, `br-AUTH-000002` |
| **Steps** | `STEP-000001` |

## Summary

First line.

Second line.

Third line.

## Design / implementation plan

The plan.

## Test plan

Run it.
"""
DOC = """# Rules

## `AUTH` Authentication

### `br-AUTH-000001-Ab3xR9pQ` First

Text one.

### `br-AUTH-000002-Ab3xR9pQ` Second

Text two.

## `DATA` Data

### `br-DATA-000001-Ab3xR9pQ` Third

Text three.
"""
PAUL = BASE.replace("| **Feature** | none |", "| **Feature** | paul's |")
DANA = BASE.replace("| **Feature** | none |", "| **Feature** | dana's |")


def _parts(kind, text):
    """A version's parts by name, the blank lines around them aside."""
    return {p.name: p.text.strip("\n") for p in part_merge._named(kind, text)}


def test_neighbouring_rows_and_a_section_all_land():
    dana = BASE.replace("| **Status** | Draft |", "| **Status** | In Progress |").replace("The plan.", "Dana's plan.")
    got = merge(ENTITY, BASE, dana, PAUL)
    assert got == merge(ENTITY, BASE, PAUL, dana) and got.contested == ()
    assert got.text == dana.replace("| none |", "| paul's |")


def test_a_part_both_changed_keeps_the_shared_version_and_the_rest_lands():
    dana = DANA.replace("Run it.", "Run it twice.")
    got = merge(ENTITY, BASE, PAUL, dana)
    assert got.text == PAUL.replace("Run it.", "Run it twice.")
    row = "| **Feature** | {} |\n"
    assert got.contested == (
        Contested("field:Feature", row.format("none"), row.format("paul's"), row.format("dana's")),
    )


def test_two_edits_of_one_section_are_never_blended_however_far_apart():
    """git merges these silently: the lines do not touch."""
    got = merge(ENTITY, BASE, BASE.replace("First line.", "Dana's."), BASE.replace("Third line.", "Devi's."))
    assert [c.part for c in got.contested] == ["section:Summary"]
    assert "Dana's." in got.text and "Devi's." not in got.text and "Devi's." in got.contested[0].incoming


def test_one_change_made_twice_is_no_conflict():
    assert merge(ENTITY, BASE, PAUL, PAUL.replace("Run it.", "Run.")).contested == ()


def test_a_list_takes_both_sides_additions_and_removals():
    one = BASE.replace("`br-AUTH-000001`, `br-AUTH-000002`", "`br-AUTH-000002`, `br-DATA-000001`")
    two = BASE.replace("`br-AUTH-000001`, `br-AUTH-000002`", "`br-AUTH-000001`, `br-AUTH-000002`, `br-DATA-000002`")
    got = merge(ENTITY, BASE, one, two, lists=["Targets"])
    assert got == merge(ENTITY, BASE, two, one, lists=["Targets"]) and got.contested == ()
    assert "| **Targets** | `br-AUTH-000002`, `br-DATA-000001`, `br-DATA-000002` |\n" in got.text
    assert [c.part for c in merge(ENTITY, BASE, one, two).contested] == ["field:Targets"]


def test_a_list_both_emptied_says_none_yet():
    one = BASE.replace("`br-AUTH-000001`, `br-AUTH-000002`", "`br-AUTH-000001`")
    two = BASE.replace("`br-AUTH-000001`, `br-AUTH-000002`", "`br-AUTH-000002`")
    assert "| **Targets** | *(none yet)* |\n" in merge(ENTITY, BASE, one, two, lists=["Targets"]).text


@pytest.mark.parametrize("swap", [False, True])
def test_a_status_moved_while_what_cites_the_entity_changed_is_a_persons(swap):
    done = BASE.replace("| Draft |", "| Completed |")
    cited = BASE.replace("`STEP-000001`", "`STEP-000001`, `STEP-000002`")
    shared, incoming = (cited, done) if swap else (done, cited)
    got = merge(ENTITY, BASE, shared, incoming, derived=["Steps"])
    assert [(c.part, c.why) for c in got.contested] == [("field:Status", CITED)]
    assert "`STEP-000002`" in got.text and ("| Draft |" in got.text) is swap


def test_a_row_each_side_adds_at_the_end_of_the_table_keeps_it_one_table():
    row = "| **Steps** | `STEP-000001` |\n"
    one, two = (BASE.replace(row, row + f"| **{n}** | x |\n") for n in ("Sprint", "Owner"))
    got = merge(ENTITY, BASE, one, two)
    assert got == merge(ENTITY, BASE, two, one) and got.contested == ()
    assert row + "| **Owner** | x |\n| **Sprint** | x |\n\n## Summary\n" in got.text


def test_a_section_added_after_the_last_one_does_not_contest_it():
    got = merge(ENTITY, BASE, BASE.replace("Run it.", "Run."), BASE + "\n## Notes\n\nA note.\n")
    assert got.contested == () and got.text.endswith("## Test plan\n\nRun.\n\n## Notes\n\nA note.\n")


def test_a_section_one_side_removed_goes_unless_the_other_changed_it():
    gone = BASE.replace("## Design / implementation plan\n\nThe plan.\n\n", "")
    assert merge(ENTITY, BASE, PAUL, gone).text == gone.replace("| none |", "| paul's |")
    got = merge(ENTITY, BASE, gone, BASE.replace("The plan.", "Mine."))
    assert got.text == gone and got.contested[0].shared is None and "Mine." in got.contested[0].incoming


def test_rules_added_at_one_place_stand_in_their_order_and_their_chapter():
    def add(n):
        rule = f"### `br-AUTH-00000{n}-Ab3xR9pQ` Added\n\nText.\n\n"
        return DOC.replace("## `DATA`", rule + "## `DATA`")

    got = merge(RULES, DOC, add(4), add(3))
    assert got == merge(RULES, DOC, add(3), add(4)) and got.contested == ()
    ids = [n for n in _parts(RULES, got.text) if n.startswith("rule:")]
    assert [i.split("-")[1] + i.split("-")[2] for i in ids] == [
        "AUTH000001",
        "AUTH000002",
        "AUTH000003",
        "AUTH000004",
        "DATA000001",
    ]
    assert got.text.count("## `DATA` Data") == 1


def test_one_rule_both_reworded_is_contested_alone():
    one = DOC.replace("Text one.", "A.").replace("Text three.", "B.")
    got = merge(RULES, DOC, one, DOC.replace("Text one.", "C.").replace("Text two.", "D."))
    assert [c.part for c in got.contested] == ["rule:br-AUTH-000001-Ab3xR9pQ"]
    assert all(t in got.text for t in ("A.", "B.", "D.")) and "C." not in got.text


@pytest.mark.parametrize(
    "incoming",
    [PAUL + "\n## Summary\n\nAgain.\n", "Prose only.\n", ""],
    ids=["two sections of one name", "nothing to name", "emptied"],
)
def test_a_file_that_is_no_list_of_parts_is_one_part(incoming):
    got = merge(ENTITY, BASE, DANA, incoming)
    assert got.text == DANA and [c.part for c in got.contested] == [parts.WHOLE]


def test_a_reordered_file_is_one_part():
    a, b = "## Design / implementation plan\n\nThe plan.\n\n", "## Test plan\n\nRun it.\n"
    moved = BASE.replace(a + b, b + "\n" + a)
    assert [c.part for c in merge(ENTITY, BASE, PAUL, moved).contested] == [parts.WHOLE]
    assert merge(ENTITY, BASE, BASE, moved).text == moved


def test_windows_line_endings_are_no_change():
    got = merge(ENTITY, BASE, PAUL, BASE.replace("\n", "\r\n").replace("Run it.", "Run."))
    assert got.contested == () and got.text == PAUL.replace("Run it.", "Run.")


# --- the promises, on generated work ------------------------------------------------------------------------------

VALUES = ("x", "y")


def _change(rng, kind, text, remove=True):
    """`text` with one to four of its parts changed, removed or added, as a person editing it would leave it."""
    split = parts.entity if kind == ENTITY else parts.rules
    found = [(p.name, p.text) for p in split(text)]
    for _ in range(rng.randrange(1, 5)):
        at = rng.randrange(len(found))
        name, body = found[at]
        value = rng.choice(VALUES)
        if name.startswith("field:Targets") or name.startswith("field:Steps"):
            ids = rng.sample(["A-1", "A-2", "A-3", "A-4"], rng.randrange(4))
            cell = ", ".join(f"`{i}`" for i in ids) or "*(none yet)*"
            found[at] = (name, f"| **{name[6:]}** | {cell} |\n")
        elif name.startswith("field:"):
            if name != "field:ID" and rng.random() < 0.7:
                found[at] = (name, f"| **{name[6:]}** | {value} |\n")
            else:
                new = rng.choice(["Owner", "Sprint"])
                if f"field:{new}" not in dict(found):
                    found.insert(at + 1, (f"field:{new}", f"| **{new}** | {value} |\n"))
        elif name.startswith(("section:", "rule:")):
            head = body.split("\n", 1)[0]
            act = rng.random()
            if act < 0.6:
                found[at] = (name, f"{head}\n\n{value}\n\n")
            elif remove and act < 0.75 and sum(n.startswith(name.split(":")[0]) for n, _ in found) > 1:
                del found[at]
            else:
                new = rng.choice(["Notes", "Risks"])
                own = f"section:{new}" if kind == ENTITY else f"rule:br-AUTH-00000{8 if new == 'Notes' else 9}-Ab3xR9pQ"
                if own not in dict(found):
                    title = f"## {new}" if kind == ENTITY else f"### `{own[5:]}` {new}"
                    found.insert(at + 1, (own, f"{title}\n\n{value}\n\n"))
    return "".join(b for _, b in found).rstrip("\n") + "\n"


def _merge(kind, base, shared, incoming):
    return merge(kind, base, shared, incoming, lists=["Targets"], derived=["Steps"])


@pytest.mark.parametrize("kind", [ENTITY, RULES])
def test_whichever_side_lands_first_only_contested_parts_differ(kind):
    rng = random.Random(53)  # noqa: S311 — a repeatable test input, no secret
    base, contested = BASE if kind == ENTITY else DOC, 0
    for _ in range(1500):
        a, b = _change(rng, kind, base), _change(rng, kind, base)
        ab, ba = _merge(kind, base, a, b), _merge(kind, base, b, a)
        left = {c.part for c in ab.contested}
        assert left == {c.part for c in ba.contested}
        contested += bool(left)
        if not left:
            assert ab.text == ba.text
        one, two = _parts(kind, ab.text), _parts(kind, ba.text)
        if parts.WHOLE in {*one, *two}:
            continue  # every rule removed: no list of parts
        assert {n: t for n, t in one.items() if n in two and n not in left} == {
            n: t for n, t in two.items() if n in one and n not in left
        }
        assert set(one) ^ set(two) <= left | {n for n in {*one, *two} if n.startswith("after:")}
    assert 150 < contested < 1490  # the input exercises both outcomes


@pytest.mark.parametrize("remove", [False, True])
@pytest.mark.parametrize("kind", [ENTITY, RULES])
def test_nothing_is_lost_silently_and_landing_twice_changes_nothing(kind, remove):
    rng = random.Random(54)  # noqa: S311 — a repeatable test input, no secret
    base = BASE if kind == ENTITY else DOC
    started = _parts(kind, base)
    for _ in range(800):
        shared, incoming = _change(rng, kind, base, remove), _change(rng, kind, base, remove)
        got = _merge(kind, base, shared, incoming)
        held, left = _parts(kind, got.text), {c.part for c in got.contested}
        again = _merge(kind, base, got.text, incoming).text
        assert _parts(kind, again) == held and (remove or again == got.text)  # removed: the order may differ
        for side in (shared, incoming):
            now = _parts(kind, side)
            for name in {*started, *now}:
                if name.startswith("after:") or name in left or name in ("field:Targets", "field:Steps"):
                    continue
                if now.get(name) != started.get(name):
                    assert held.get(name) == now.get(name)


@pytest.mark.parametrize("remove", [False, True])
def test_three_people_land_in_any_order(remove):
    """The same text when nobody removes a part; when someone does, the same parts, those added beside it in any
    order."""
    rng = random.Random(55)  # noqa: S311 — a repeatable test input, no secret
    agreed = 0
    for _ in range(400):
        work = [_change(rng, ENTITY, BASE, remove) for _ in range(3)]
        ends, clear = [], True
        for order in itertools.permutations(work):
            shared = BASE
            for one in order:
                got = _merge(ENTITY, BASE, shared, one)
                shared, clear = got.text, clear and not got.contested
            ends.append(_parts(ENTITY, shared) if remove else shared)
        if clear:
            agreed += 1
            assert all(end == ends[0] for end in ends)
    assert agreed > 20
