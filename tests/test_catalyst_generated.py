"""Merging what catalyst generates (REQ-000144): the pure three-way merges, then two people sharing through git and
through a server, whose work meets only in an index, a back-reference field or the signers ledger."""

from __future__ import annotations

import itertools
import random

import pytest

import test_catalyst_criterion as shared
from catalyst import criterion as cr, gates, generated, indexes, journal as j, store
from catalyst.__main__ import main
from catalyst.corpus import load_corpus
from catalyst.deployment import load
from test_catalyst_criterion import allow_file_submodules, world  # noqa: F401 (the shared-criterion fixtures)
from test_catalyst_serve import machines, server  # noqa: F401 (the two-machine fixtures)

HEAD = "# Items index\n\nProse.\n\n| ID | Title | Status |\n|---|---|---|\n"


def _index(rows: dict[int, str]) -> str:
    body = "".join(f"| [ITEM-{n:06d}-aa]({n:06d}.md) | {t} | Open |\n" for n, t in sorted(rows.items()))
    return HEAD + body


def _entity(status="Open", steps="", text="Text.") -> str:
    return f"# `ITEM-000001` — T\n\n| Field | Value |\n|---|---|\n| **Status** | {status} |\n| **Steps** | {steps} |\n\n{text}\n"


def test_an_index_keeps_what_each_side_added_changed_and_removed():
    base = _index({1: "one", 2: "two", 3: "three"})
    ours = _index({1: "ONE", 2: "two", 3: "three", 5: "five"})
    theirs = _index({1: "one", 3: "three", 4: "four"})
    want = _index({1: "ONE", 3: "three", 4: "four", 5: "five"})
    assert generated.merge_index(base, ours, theirs) == want == generated.merge_index(base, theirs, ours)
    assert generated.merge_index(base, _index({1: "mine"}), _index({1: "theirs"})) is None  # one row, both changed
    assert generated.merge_index(base, ours.replace("Prose", "A"), theirs.replace("Prose", "B")) is None
    assert "New prose." in (generated.merge_index(base, ours.replace("Prose.", "New prose."), theirs) or "")


def test_index_merges_do_not_depend_on_order():
    """Any order of landing gives the same index, for changes made from one version."""
    rnd = random.Random(7)  # noqa: S311 (a repeatable test, not a secret)
    for _ in range(300):
        base = {n: f"t{n}" for n in range(1, 6)}
        sides = []
        for k in range(3):  # each side changes rows of its own, and may add some
            mine = dict(base)
            for n in (k + 1,):
                if rnd.random() < 0.5:
                    mine.pop(n)
                else:
                    mine[n] = f"by{k}"
            mine.update({10 + k * 10 + i: f"new{k}" for i in range(rnd.randint(0, 3))})
            sides.append(_index(mine))
        found = set()
        for order in itertools.permutations(sides):
            tip = _index(base)
            for side in order:
                tip = generated.merge_index(_index(base), side, tip) or pytest.fail("not merged")
            found.add(tip)
        assert len(found) == 1


def test_a_back_reference_field_merges_beside_one_sides_edit():
    merge = lambda b, o, t: generated.merge_entity(b, o, t, {"Steps"})  # noqa: E731
    base = _entity(steps="`S-1`")
    a, b = _entity(steps="`S-1`, `S-3`"), _entity(steps="`S-1`, `S-2`")
    assert merge(base, a, b) == _entity(steps="`S-1`, `S-2`, `S-3`") == merge(base, b, a)
    edited = _entity(steps="`S-1`", text="Edited.")
    assert merge(base, edited, b) == _entity(steps="`S-1`, `S-2`", text="Edited.") == merge(base, b, edited)
    assert merge(base, edited, _entity(steps="`S-1`", text="Otherwise.")) is None  # both wrote
    done = _entity(status="Done", steps="`S-1`")
    assert merge(base, done, b) is None and merge(base, b, done) is None  # its guard may no longer hold


def test_the_signers_ledger_keeps_both_first_signatures():
    assert (
        generated.merge_lines("a\n", "a\nc\n", "a\nb\n")
        == "a\nb\nc\n"
        == generated.merge_lines("a\n", "a\nb\n", "a\nc\n")
    )
    assert generated.merge_lines("a\n", "", "a\nb\n") is None  # a line removed is a human's


def _errors(dep) -> str:
    return "\n".join(str(i) for i in j.verify(dep) if i.level == "error")


def test_two_people_cite_one_entity_and_both_publish_on_git(world, monkeypatch):  # noqa: F811
    """Both sides extend the same generated row, which git alone reports as a conflict."""
    monkeypatch.setattr(generated, "merger", _with_steps(generated.merger))
    for who, step in (("ada", "`S-1`"), ("bob", "`S-2`")):
        _rewrite(load(world[who]), "| Open |\n", f"| Open |\n| **Steps** | {step} |\n", who)
    a = shared.push(world, "ada", "a step")
    shared.merge_topic(world, a.branch)
    shared.push(world, "bob", "another", checker=_errors)
    text = (load(world["bob"]).root / "items" / "ITEM-000001-first-item.md").read_text(encoding="utf-8")
    assert "| **Steps** | `S-1`, `S-2` |" in text


def test_a_conflict_in_what_people_wrote_still_stops_a_push_on_git(world):  # noqa: F811
    for who in ("ada", "bob"):
        _rewrite(load(world[who]), "Text.", f"Text by {who}.", who)
    a = shared.push(world, "ada", "text")
    shared.merge_topic(world, a.branch)
    with pytest.raises(cr.CriterionConflict, match="ITEM-000001"):
        shared.push(world, "bob", "text")
    assert "Text by bob." in (load(world["bob"]).root / "items" / "ITEM-000001-first-item.md").read_text()


def _with_steps(real):
    """The fixture module declares no back-reference: treat `Steps` as one, as the merge sees a module's."""

    def merger(dep, rel):
        if rel.startswith("items/ITEM-"):
            return lambda b, o, t: generated.merge_entity(b, o, t, {"Steps"})
        return real(dep, rel)

    return merger


def _rewrite(dep, old: str, new: str, who: str, newline: str | None = None) -> None:
    """Edit the item by hand and journal it; `newline` is the line ending the editor saves with (the platform's)."""
    f = dep.root / "items" / "ITEM-000001-first-item.md"
    text = f.read_text(encoding="utf-8")
    assert old in text
    f.write_text(text.replace(old, new, 1), encoding="utf-8", newline=newline)
    j.append(
        dep,
        j.AppendRequest(
            command="/edit",
            action="update",
            artifact="ITEM-000001",
            targets=[],
            intent=[f"{who} edits the item"],
            files=[str(f)],
            actor=who,
        ),
    )


def test_a_version_git_merged_has_both_authors(world):  # noqa: F811
    _rewrite(load(world["ada"]), "| Open |", "| Done |", "ada")
    _rewrite(load(world["bob"]), "Text.", "Text, edited by Bob.", "bob")
    a = shared.push(world, "ada", "status")
    shared.merge_topic(world, a.branch)
    shared.push(world, "bob", "text")
    dep = load(world["bob"])
    corpus = load_corpus(dep)
    item = next(i for i in corpus.artifacts if i.startswith("ITEM-000001"))
    path, blob = gates.version(dep, corpus, item)
    assert sorted(gates.authors(dep, path, blob)) == ["ada", "bob"]


def test_the_author_of_a_version_taken_to_settle_a_conflict_stays_one(world):  # noqa: F811
    """BUG-000103, on git: Bob settles by taking Ada's text; she could then approve it as if it were his."""
    for who in ("ada", "bob"):
        _rewrite(load(world[who]), "Text.", f"Text by {who}.", who)
    shared.merge_topic(world, shared.push(world, "ada", "hers").branch)
    with pytest.raises(cr.CriterionConflict):
        shared.push(world, "bob", "his")
    dep = load(world["bob"])
    shared.git(dep.root, "rebase", "-q", "-X", "ours", "origin/criterion")  # `ours` is the shared side here
    _rewrite(dep, "Text by ada.", "Text by ada.", "bob")
    shared.push(world, "bob", "settled")
    corpus = load_corpus(dep)
    path, blob = gates.version(dep, corpus, next(i for i in corpus.artifacts if i.startswith("ITEM-000001")))
    assert "Text by ada." in (dep.root / path.removeprefix(j.WC)).read_text(encoding="utf-8")
    assert "ada" in gates.authors(dep, path, blob)


def _publish(who: str) -> int:
    return main(["share", "push", "-m", f"{who}'s work", "--as", who, "--yes"])


def _criterion_errors(dep) -> list[str]:
    """What `verify` finds wrong with the criterion's files (Bob's product is a bare folder with `catalyst.toml`)."""
    return [str(i) for i in j.verify(dep) if i.level == "error" and j.WC in i.message]


def test_two_people_each_create_an_entity_and_both_publish_through_a_server(machines, capsys):  # noqa: F811
    shared.add_item(machines("ada"), "ada", "From Ada")
    shared.add_item(machines("bob"), "bob", "From Bob")
    machines("ada")
    assert _publish("ada") == 0
    bob = machines("bob")
    assert _publish("bob") == 0, capsys.readouterr().err
    dep = load(bob)
    index = (dep.root / "items" / "items.md").read_text(encoding="utf-8")
    assert "From Ada" in index and "From Bob" in index
    assert indexes.regenerate(dep, load_corpus(dep), write=False) == []
    assert _criterion_errors(dep) == [] and not [p for p in j.unjournaled(dep) if p.startswith(j.WC)]
    ada = machines("ada")
    assert main(["share", "pull"]) == 0
    assert (load(ada).root / "items" / "items.md").read_text(encoding="utf-8") == index


def test_a_pull_merges_generated_content_and_journals_it(machines, capsys):  # noqa: F811
    shared.add_item(machines("ada"), "ada", "From Ada")
    bob = machines("bob")
    shared.add_item(bob, "bob", "From Bob")
    machines("ada")
    assert _publish("ada") == 0
    machines("bob")
    dep = load(bob)
    share = store.share_for(dep)
    with pytest.raises(store.ShareError, match=r"items/items\.md"):
        share.pull()  # nobody to sign the merge: nothing is merged
    assert "From Ada" not in (dep.root / "items" / "items.md").read_text(encoding="utf-8")
    share.pull(lambda: load_corpus(dep).user("bob"))
    dep = load(bob)
    assert "From Ada" in (dep.root / "items" / "items.md").read_text(encoding="utf-8")
    assert _criterion_errors(dep) == [] and not [p for p in j.unjournaled(dep) if p.startswith(j.WC)]
    assert _publish("bob") == 0


def test_both_authors_of_an_entity_a_pull_merged_are_recorded(machines, monkeypatch):  # noqa: F811
    monkeypatch.setattr(generated, "merger", _with_steps(generated.merger))
    ada, bob = machines("ada"), machines("bob")
    _rewrite(load(bob), "Text.", "Text, edited by Bob.", "bob")
    machines("ada")
    _rewrite(load(ada), "| Open |\n", "| Open |\n| **Steps** | `S-1` |\n", "ada")
    assert _publish("ada") == 0
    machines("bob")
    assert _publish("bob") == 0
    dep = load(bob)
    corpus = load_corpus(dep)
    path, blob = gates.version(dep, corpus, next(i for i in corpus.artifacts if i.startswith("ITEM-000001")))
    assert sorted(gates.authors(dep, path, blob)) == ["ada", "bob"]


def test_an_editor_that_saves_windows_line_endings_does_not_block_the_merge(machines, monkeypatch, capsys):  # noqa: F811
    """As on Windows: git stores the file with LF (`core.autocrlf`), the working copy holds CRLF on every line."""
    monkeypatch.setattr(generated, "merger", _with_steps(generated.merger))
    for name, value in {"COUNT": "1", "KEY_0": "core.autocrlf", "VALUE_0": "true"}.items():
        monkeypatch.setenv(f"GIT_CONFIG_{name}", value)
    ada, bob = machines("ada"), machines("bob")
    _rewrite(load(bob), "Text.", "Text, edited by Bob.", "bob", newline="\r\n")
    machines("ada")
    _rewrite(load(ada), "| Open |\n", "| Open |\n| **Steps** | `S-1` |\n", "ada", newline="\r\n")
    assert _publish("ada") == 0
    machines("bob")
    assert _publish("bob") == 0, capsys.readouterr().err
    text = (load(bob).root / "items" / "ITEM-000001-first-item.md").read_text(encoding="utf-8")
    assert "Text, edited by Bob." in text and "`S-1`" in text
    assert _criterion_errors(load(bob)) == []
