"""A push through git merges by part, and asks about what both sides changed (REQ-000146, FR-000626, FR-000628)."""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

import pytest

import schema_check
import test_catalyst_criterion as shared
from catalyst import criterion as cr, journal as j, shared_merge
from catalyst.__main__ import main
from catalyst.corpus import load_corpus
from catalyst.deployment import load
from catalyst_fixtures import USERID, journal_entries
from test_catalyst_criterion import allow_file_submodules, world  # noqa: F401
from test_catalyst_generated import _errors, _rewrite

KERNEL = Path(__file__).resolve().parent.parent / "framework" / "kernel"
ITEM_ID = f"ITEM-000001-{USERID}"
ITEM = "items/ITEM-000001-first-item.md"
KEY = j.WC + ITEM
LONG = "First line.\n\nSecond.\n\nThird.\n\nFourth.\n\nLast line."


@pytest.fixture
def pair(world):  # noqa: F811
    """Ada and Bob on one criterion that can hold reconciliation cases, with a long section to edit."""
    folder = load(world["ada"]).root / "reconciliations" / "templates"
    folder.mkdir(parents=True)
    shutil.copyfile(KERNEL / "templates" / "reconciliation.template.md", folder / "TEMPLATE-RECONCILIATION-v1.md")
    _rewrite(load(world["ada"]), "Text.", LONG, "ada")
    _land(world, "ada")
    cr.sync(load(world["bob"]))
    return world


def _land(world, who: str, **kw) -> cr.PushResult:  # noqa: F811
    """`who` pushes, and the pull request is merged."""
    dep = load(world[who])
    signer = load_corpus(dep).user(who)
    done = cr.push(dep, signer, f"{who}'s work", open_pr=False, checker=_errors, **kw)
    shared.merge_topic(world, done.branch)
    return done


def _asks(world, who: str = "bob", **kw) -> list[shared_merge.Question]:  # noqa: F811
    with pytest.raises(cr.Unanswered) as stopped:
        _land(world, who, **kw)
    return stopped.value.questions


def _text(world, who: str = "bob", rel: str = ITEM) -> str:  # noqa: F811
    return (load(world[who]).root / rel).read_text(encoding="utf-8")


def _merge_entry(world, who: str = "bob") -> dict:  # noqa: F811
    root = load(world[who]).root
    entry = [e for e in journal_entries(root) if e["artifact"].startswith("files merged by rebasing")][-1]
    assert schema_check.problems(entry, schema_check.load("journal-entry")) == []
    return entry


def test_neighbouring_rows_and_other_parts_land_without_a_question(pair):
    _rewrite(load(pair["ada"]), "| Open |", "| Done |", "ada")
    _rewrite(load(pair["bob"]), "| **Domain** | `AUTH` |\n", "| **Domain** | `AUTH` |\n| **Owner** | Bob |\n", "bob")
    _rewrite(load(pair["bob"]), "Second.", "Second, by Bob.", "bob")
    _land(pair, "ada")
    assert _land(pair, "bob").cases == []
    text = _text(pair)
    assert "| Done |" in text and "| **Owner** | Bob |" in text and "Second, by Bob." in text
    entry = _merge_entry(pair)
    assert sorted(entry["authors"][KEY]) == ["ada", "bob"] and "contested" not in entry
    assert set(entry["versions"][KEY]) == {"base", "shared", "incoming"}


def test_two_edits_of_one_section_are_asked_about_where_git_blends_them(pair):
    _rewrite(load(pair["ada"]), "First line.", "First, by Ada.", "ada")
    _rewrite(load(pair["bob"]), "Last line.", "Last, by Bob.", "bob")
    _land(pair, "ada")
    (q,) = _asks(pair)
    assert q.title == f"{ITEM_ID}, section Description"
    assert "First, by Ada." in q.show() and "Last, by Bob." in q.show()
    # nothing moved: Bob's text is his still, no rebase is under way, nothing was pushed
    wc = load(pair["bob"]).root
    assert "Last, by Bob." in _text(pair) and "by Ada" not in _text(pair)
    assert shared.git(wc, "status", "--porcelain") == "" and shared.git(wc, "ls-remote", "origin", "bob/*") == ""


def test_the_shared_version_taken_closes_the_matter(pair):
    _rewrite(load(pair["ada"]), "Second.", "By Ada.", "ada")
    _rewrite(load(pair["bob"]), "Second.", "By Bob.", "bob")
    _rewrite(load(pair["bob"]), "| Open |", "| Done |", "bob")
    _land(pair, "ada")
    (q,) = _asks(pair)
    assert _land(pair, "bob", answers={q.code: shared_merge.SHARED}).cases == []
    assert "By Ada." in _text(pair) and "By Bob." not in _text(pair) and "| Done |" in _text(pair)
    assert _merge_entry(pair)["contested"] == {KEY: {"section:Description": "shared"}}
    assert not load_corpus(load(pair["bob"])).by_prefix.get("RECON")


@pytest.mark.parametrize("clock", ["running", "stopped"])
def test_a_dispute_opens_one_case_holding_both_and_the_rest_lands(pair, monkeypatch, clock):
    """Also when everything is journaled within one second, as on a fast machine: the journal still reads in order."""
    if clock == "stopped":
        at = j.now()
        monkeypatch.setattr(j, "now", lambda: at)
    _rewrite(load(pair["ada"]), "Second.", "By Ada.", "ada")
    _rewrite(load(pair["bob"]), "Second.", "By Bob.", "bob")
    _rewrite(load(pair["bob"]), "| Open |", "| Done |", "bob")
    _land(pair, "ada")
    (q,) = _asks(pair)
    (case_id,) = _land(pair, "bob", answers={q.code: shared_merge.DISPUTED}).cases
    assert "By Ada." in _text(pair) and "By Bob." not in _text(pair) and "| Done |" in _text(pair)
    entry = _merge_entry(pair)
    assert entry["contested"] == {KEY: {"section:Description": case_id}}
    dep = load(pair["bob"])
    (case,) = load_corpus(dep).artifacts[case_id]
    versions = entry["versions"][KEY]
    assert versions["shared"] in case.get("Baseline") and versions["incoming"] in case.get("Proposed")
    assert case.get("Status").strip() == "Open" and case.get("Entity").strip("` ") == ITEM_ID
    body = case.file.read_text(encoding="utf-8")
    assert "By Ada." in body and "By Bob." in body
    assert case_id in (dep.root / "reconciliations" / "reconciliations.md").read_text(encoding="utf-8")
    made = [e for e in journal_entries(dep.root) if e["artifact"] == case_id]
    assert [(e["action"], e["actor"]) for e in made] == [("create", "bob")]
    # Ada gets it, and disputing the same entity again adds to the open case
    cr.sync(load(pair["ada"]))
    cr.sync(load(pair["bob"]))
    _rewrite(load(pair["ada"]), "By Ada.", "By Ada, again.", "ada")
    _rewrite(load(pair["bob"]), "By Ada.", "By Bob, again.", "bob")
    _land(pair, "bob")
    (q,) = _asks(pair, "ada")
    assert _land(pair, "ada", answers={q.code: shared_merge.DISPUTED}).cases == [case_id]
    (case,) = load_corpus(load(pair["ada"])).artifacts[case_id]
    assert "Another version, disputed: section Description" in case.file.read_text(encoding="utf-8")


def test_an_answer_counts_only_for_the_versions_it_was_given_for(pair):
    _rewrite(load(pair["ada"]), "Second.", "By Ada.", "ada")
    _rewrite(load(pair["bob"]), "Second.", "By Bob.", "bob")
    _land(pair, "ada")
    (q,) = _asks(pair)
    cr.sync(load(pair["ada"]))
    _rewrite(load(pair["ada"]), "By Ada.", "By Ada, once more.", "ada")
    _land(pair, "ada")
    (again,) = _asks(pair, answers={q.code: shared_merge.SHARED})
    assert again.code != q.code and "once more" in again.show()


@pytest.mark.parametrize(("renames", "edits"), [("ada", "bob"), ("bob", "ada")])
def test_an_entity_one_side_renamed_takes_the_others_edit(pair, renames, edits):
    say = ("--as", renames, "--intent", "a better title")
    assert main(["--project", str(pair[renames]), "rename", ITEM_ID, "--title", "A much better name", *say]) == 0
    _rewrite(load(pair[edits]), LONG, "Written anew, so that git sees no rename.", edits)
    _land(pair, "ada")
    _land(pair, "bob")
    root = load(pair["bob"]).root
    assert [p.name for p in (root / "items").glob("ITEM-*.md")] == ["ITEM-000001-a-much-better-name.md"]
    text = _text(pair, rel="items/ITEM-000001-a-much-better-name.md")
    assert "A much better name" in text.splitlines()[0] and "Written anew" in text


def test_two_new_titles_are_one_question_and_one_file(pair):
    for who in ("ada", "bob"):
        say = ("--as", who, "--intent", "a better title")
        assert main(["--project", str(pair[who]), "rename", ITEM_ID, "--title", f"Named by {who}", *say]) == 0
    _land(pair, "ada")
    (q,) = _asks(pair)
    assert q.contested.part == "title"
    _land(pair, "bob", answers={q.code: shared_merge.SHARED})
    assert [p.name for p in (load(pair["bob"]).root / "items").glob("ITEM-*.md")] == ["ITEM-000001-named-by-ada.md"]


def _squash(world, branch: str) -> None:  # noqa: F811
    """What a host does when a pull request is merged as one new commit."""
    clone = world["tmp"] / "squash"
    shared.subprocess.run(["git", "clone", "-q", "-b", "criterion", str(world["remote"]), str(clone)], check=True)
    for key, value in (("user.name", "GitHub"), ("user.email", "gh@example.com")):
        shared.git(clone, "config", key, value)
    shared.git(clone, "merge", "-q", "--squash", f"origin/{branch}")
    shared.git(clone, "commit", "-q", "-m", "squashed")
    shared.git(clone, "push", "-q", "origin", "criterion")


@pytest.mark.parametrize("ada_too", [False, True])
def test_work_shared_as_another_commit_is_not_the_other_side_of_a_conflict(pair, ada_too):
    """A pull request squashed when merged: the shared branch holds Bob's own first version, not a rival one, even
    once Ada changed something else on top of it."""
    _rewrite(load(pair["bob"]), "Second.", "Bob's first.", "bob")
    root = load(pair["bob"]).root
    dep = load(pair["bob"])
    first = cr.push(dep, load_corpus(dep).user("bob"), "first", open_pr=False, checker=_errors)
    _squash(pair, first.branch)
    if ada_too:
        cr.sync(load(pair["ada"]))
        _rewrite(load(pair["ada"]), "| Open |", "| Done |", "ada")
        _land(pair, "ada")
    _rewrite(load(pair["bob"]), "Bob's first.", "Bob's second.", "bob")
    _land(pair, "bob")
    assert ("| Done |" in _text(pair)) == ada_too
    assert "Bob's second." in _text(pair) and shared.git(root, "status", "--porcelain") == ""


def test_windows_line_endings_are_no_change_of_ours(pair):
    """BUG seen on Windows: git holds CRLF, the merge is Bob's own text, and rewriting it with LF left it uncommitted."""
    _rewrite(load(pair["bob"]), "Second.", "Bob's first.", "bob", newline="\r\n")
    dep = load(pair["bob"])
    met = shared_merge.Meeting(dep, {ITEM: ("a", "a", "b")}, {}, {"a": b"# T\n", "b": b"# U\r\n"}.__getitem__)
    assert met.content(ITEM) == b"# U\r\n"
    _rewrite(load(pair["ada"]), "| Open |", "| Done |", "ada", newline="\r\n")
    _land(pair, "ada")
    _land(pair, "bob")
    assert "| Done |" in _text(pair) and "Bob's first." in _text(pair)
    assert shared.git(dep.root, "status", "--porcelain") == ""


def test_a_checkout_with_windows_line_endings_is_left_clean(pair, monkeypatch):
    """git stores LF and checks out CRLF (`core.autocrlf`): a merged file written with LF has another size than the one
    git noted, which it calls modified without looking further, unless it is told of it."""
    for name, value in {"COUNT": "1", "KEY_0": "core.autocrlf", "VALUE_0": "true"}.items():
        monkeypatch.setenv(f"GIT_CONFIG_{name}", value)
    dep = load(pair["bob"])
    root = dep.root
    _rewrite(dep, "Second.", "Bob's first.", "bob", newline="\r\n")
    first = cr.push(dep, load_corpus(dep).user("bob"), "first", open_pr=False, checker=_errors)
    _squash(pair, first.branch)
    _rewrite(dep, "Bob's first.", "Bob's second.", "bob", newline="\r\n")
    real = cr._rebase

    def rebase_a_while_ago(*args):
        """git compares the content after all when a file is as recent as its note of it."""
        real(*args)
        os.utime(root / ITEM, (1_700_000_000, 1_700_000_000))
        shared.git(root, "update-index", "-q", "--refresh")

    monkeypatch.setattr(cr, "_rebase", rebase_a_while_ago)
    _land(pair, "bob")
    assert "Bob's second." in _text(pair) and shared.git(root, "status", "--porcelain") == ""


def test_several_commits_meet_the_shared_version_once(pair):
    root = load(pair["bob"]).root
    for new, old in (("One.", "Second."), ("Two.", "One."), ("Three.", "Two.")):
        _rewrite(load(pair["bob"]), old, new, "bob")
        shared.git(root, "add", "-A")
        shared.git(root, "commit", "-q", "-m", new)
    _rewrite(load(pair["ada"]), "Second.", "By Ada.", "ada")
    _land(pair, "ada")
    (q,) = _asks(pair)
    (case,) = _land(pair, "bob", answers={q.code: shared_merge.DISPUTED}).cases
    assert "By Ada." in _text(pair)
    assert "Three." in load_corpus(load(pair["bob"])).artifacts[case][0].file.read_text(encoding="utf-8")


def test_a_dispute_that_can_open_no_case_moves_nothing(pair, monkeypatch):
    from catalyst import proposals

    def refuse(*_a, **_k):
        raise proposals.ProposalError("no reconciliations folder")

    _rewrite(load(pair["ada"]), "Second.", "By Ada.", "ada")
    _rewrite(load(pair["bob"]), "Second.", "By Bob.", "bob")
    _land(pair, "ada")
    (q,) = _asks(pair)
    monkeypatch.setattr(proposals, "conflict_case", refuse)
    with pytest.raises(cr.CriterionError, match="no case can be opened"):
        _land(pair, "bob", answers={q.code: shared_merge.DISPUTED})
    assert "By Bob." in _text(pair)


def test_the_command_asks_then_takes_the_answer(pair, monkeypatch, capsys):
    monkeypatch.setattr(cr, "_check", lambda dep: "")
    _rewrite(load(pair["ada"]), "Second.", "By Ada.", "ada")
    _rewrite(load(pair["bob"]), "Second.", "By Bob.", "bob")
    _land(pair, "ada")
    capsys.readouterr()
    push = ["--project", str(pair["bob"]), "share", "push", "-m", "his", "--as", "bob", "--no-pr", "--yes"]
    assert main(push) == 3
    said = capsys.readouterr()
    assert "By Ada." in said.out and "By Bob." in said.out and "never an agent's" in said.err
    code = re.search(r"\[([0-9a-f]{8})\]", said.out).group(1)
    with pytest.raises(SystemExit, match="not both"):
        main([*push, "--dispute", code, "--take-shared", code])
    assert main([*push, "--json", "--dispute", code]) == 0
    out = capsys.readouterr().out
    printed = json.loads(out[out.index("{") :])
    assert len(printed["cases"]) == 1 and schema_check.problems(printed, schema_check.load("share-push")) == []


def test_a_terminal_asks_part_by_part(pair, monkeypatch, capsys):
    monkeypatch.setattr(cr, "_check", lambda dep: "")
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    _rewrite(load(pair["ada"]), "Second.", "By Ada.", "ada")
    _rewrite(load(pair["bob"]), "Second.", "By Bob.", "bob")
    _land(pair, "ada")
    push = ["--project", str(pair["bob"]), "criterion", "push", "-m", "his", "--as", "bob", "--no-pr", "--yes"]
    replies = iter(["", "s"])
    monkeypatch.setattr("builtins.input", lambda _: next(replies))
    assert main(push) == 3 and "By Bob." in _text(pair)
    assert main(push) == 0 and "By Ada." in _text(pair)
