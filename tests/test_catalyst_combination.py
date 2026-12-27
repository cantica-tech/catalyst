"""Work that is fine alone and wrong together opens a case, however the criterion is shared (REQ-000146, FR-000630)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

import schema_check
from catalyst import combination, combined, criterion as cr, journal as j
from catalyst.__main__ import main
from catalyst.corpus import load_corpus
from catalyst.deployment import load
from catalyst_fixtures import USERID, artifact, make_project
from test_catalyst_criterion import allow_file_submodules, merge_topic, world  # noqa: F401
from test_catalyst_generated import _publish, _rewrite
from test_catalyst_serve import _app, machines, server  # noqa: F401 (the two-machine fixtures)
from test_catalyst_serve_landing import _admin_pushes, _holds_cases, _open_policy, _signs, repo  # noqa: F401
from test_catalyst_shared_merge import _errors, _land

KERNEL = Path(__file__).resolve().parent.parent / "framework" / "kernel"
RULES = "rules/business/br-business-rules.md"
RULE, ITEM_ID = f"br-AUTH-000001-{USERID}", f"ITEM-000001-{USERID}"
SHARE_PUSH = schema_check.load("share-push")
COMBINED = schema_check.load("criterion-combined")
RETIRE = ("**Status:** ✅", "**Status:** 🗑")


def _journaled(project, who: str, path: str, text: str, action: str = "update") -> None:
    dep = load(project)
    f = dep.root / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(text.encode("utf-8"))
    request = j.AppendRequest(
        command="/edit", action=action, artifact=path, targets=[], intent=[f"{who} works"], files=[str(f)], actor=who
    )
    j.append(dep, request)


def _retires(project, who: str) -> None:
    text = (load(project).root / RULES).read_text(encoding="utf-8")
    assert RETIRE[0] in text
    _journaled(project, who, RULES, text.replace(*RETIRE))


def _adds(project, who: str, new: str = "ITEM") -> str:
    """New work that cites the rule (an item), or leads to it through the first item (a sub). Its ID."""
    folder, link = ("items", {"Targets": f"`{RULE}`", "Domain": "`AUTH`"}) if new == "ITEM" else ("subs", {})
    made = f"{new}-000002-{USERID}"
    fields = {
        "ID": f"`{made}`",
        "Status": "Open",
        **(link or {"Item": f"`{ITEM_ID}`"}),
        "Signed-off-by": "Ada Lovelace",
    }
    _journaled(project, who, f"{folder}/{new}-000002-more.md", artifact(made, "More", fields), "create")
    return made


def _template(root: Path) -> None:
    folder = root / "reconciliations" / "templates"
    folder.mkdir(parents=True)
    shutil.copyfile(KERNEL / "templates" / "reconciliation.template.md", folder / "TEMPLATE-RECONCILIATION-v1.md")


def _cases(project) -> list:
    dep = load(project)
    return load_corpus(dep).by_prefix.get("RECON", [])


def _names_both(project, made: str) -> None:
    (case,) = _cases(project)
    body = case.file.read_text(encoding="utf-8")
    assert made in case.get("Entity") and RULE in case.get("Entity") and case.get("Status").strip() == "Open"
    assert RULES in body and made in body and "ada" in body.lower() and "bob" in body.lower() and "{{" not in body


def _both_landed(project, made: str) -> None:
    corpus = load_corpus(load(project))
    assert corpus.rules[RULE][0].retired and made in corpus.artifacts


# --- through git


@pytest.fixture
def pair(world):  # noqa: F811
    """Ada and Bob on one criterion that can hold cases."""
    _template(load(world["ada"]).root)
    _rewrite(load(world["ada"]), "Text.", "Some text.", "ada")
    _land(world, "ada")
    cr.sync(load(world["bob"]))
    return world


@pytest.mark.parametrize("new", ["ITEM", "SUB"])
@pytest.mark.parametrize("first", ["retired", "added"])
def test_a_rule_retired_while_work_leads_to_it_opens_a_case(pair, first, new):
    retires, adds = ("ada", "bob") if first == "retired" else ("bob", "ada")
    _retires(pair[retires], retires)
    made = _adds(pair[adds], adds, new)
    assert _land(pair, "ada").together == []
    done = _land(pair, "bob")
    (told,) = done.together
    assert told["entities"] == [made, RULE] and told["case"] == _cases(pair["bob"])[0].id
    _both_landed(pair["bob"], made)
    _names_both(pair["bob"], made)
    assert cr.dirty(load(pair["bob"]).root) == []
    _rewrite(load(pair["bob"]), "Some text.", "More text.", "bob")
    assert _land(pair, "bob").together == []  # told once
    cr.sync(load(pair["ada"]))
    _names_both(pair["ada"], made)


def test_a_problem_one_side_had_already_is_no_combination(pair):
    _retires(pair["ada"], "ada")
    _adds(pair["ada"], "ada")
    _rewrite(load(pair["bob"]), "Some text.", "Bob's text.", "bob")
    _land(pair, "ada")
    assert _land(pair, "bob").together == [] and _cases(pair["bob"]) == []


def test_a_case_that_cannot_be_opened_does_not_stop_the_push(world):  # noqa: F811
    _retires(world["ada"], "ada")  # no template to open a case with
    made = _adds(world["bob"], "bob")
    _land(world, "ada")
    (told,) = _land(world, "bob").together
    assert told["case"] is None and "no case could be opened" in told["why"]
    _both_landed(world["bob"], made)


# --- through a server


@pytest.fixture
def served(machines, server):  # noqa: F811
    """The two machines, on a server that can hold cases and sign them."""
    _app(server).set_meta("members.actor", json.dumps({"name": "Ada Lovelace", "userid": USERID}))
    for who in ("ada", "bob"):
        _template(load(machines(who)).root)
    return machines


@pytest.mark.parametrize("pulls", [False, True])
@pytest.mark.parametrize("first", ["retired", "added"])
def test_a_push_to_a_server_opens_the_case(served, capsys, first, pulls):
    """No file moved on both sides, so nothing makes the second one pull; one who did pull is told the same."""
    retires, adds = ("ada", "bob") if first == "retired" else ("bob", "ada")
    _retires(served(retires), retires)
    made = _adds(served(adds), adds)
    served("ada")
    assert _publish("ada") == 0
    bob = served("bob")
    if pulls:
        assert main(["share", "pull"]) == 0
    capsys.readouterr()
    assert _publish("bob") == 0
    said = capsys.readouterr().out
    assert "fine alone, wrong together" in said and "names both changes" in said
    assert main(["share", "pull"]) == 0
    _both_landed(bob, made)
    _names_both(bob, made)
    _rewrite(load(bob), "Text.", "More text.", "bob")
    capsys.readouterr()
    assert _publish("bob") == 0 and "wrong together" not in capsys.readouterr().out  # told once
    ada = served("ada")
    assert main(["share", "pull"]) == 0
    _names_both(ada, made)


def test_what_a_push_through_a_server_prints_follows_its_schema(served, capsys):
    _retires(served("ada"), "ada")
    made = _adds(served("bob"), "bob")
    served("ada")
    assert _publish("ada") == 0
    served("bob")
    capsys.readouterr()
    assert main(["share", "push", "-m", "work", "--as", "bob", "--yes", "--json"]) == 0
    done = json.loads(capsys.readouterr().out)
    assert schema_check.problems(done, SHARE_PUSH) == []
    assert [t["entities"] for t in done["together"]] == [[made, RULE]]


def test_work_done_after_a_pull_did_not_meet_what_it_brought(served, capsys):
    """Bob cites a rule he has seen retired: his own mistake, which `check` tells him; nobody else's work met it."""
    _retires(served("ada"), "ada")
    assert _publish("ada") == 0
    served("bob")
    assert main(["share", "pull"]) == 0
    _publish("bob")  # his own template, published
    assert main(["share", "pull"]) == 0
    bob = served("bob")
    _adds(bob, "bob")
    capsys.readouterr()
    assert _publish("bob") == 0 and "wrong together" not in capsys.readouterr().out


def test_the_shared_branch_taken_in_opens_the_case(repo, machines):  # noqa: F811
    app, bare, work = repo
    _signs(app)
    _holds_cases(app, work, bare)
    made = _adds(machines("bob"), "bob")
    assert _publish("bob") == 0
    _admin_pushes(work, bare, RULES, lambda t: t.replace(*RETIRE))
    assert _open_policy(app).tick()["taken_in"]
    _, _, corpus = app.loaded()
    (case,) = corpus.by_prefix["RECON"]
    assert made in case.get("Entity") and RULE in case.get("Entity") and "Bob" in case.get("Proposer")
    assert corpus.rules[RULE][0].retired and made in corpus.artifacts


# --- two pull requests merged one after the other


def _lands_beside(pair, first: str, second: str) -> None:
    """Both push, neither seeing the other's work, then both pull requests are merged on the host."""
    topics = []
    for who in (first, second):
        dep = load(pair[who])
        done = cr.push(dep, load_corpus(dep).user(who), f"{who}'s work", open_pr=False, checker=_errors)
        assert done.together == []
        topics.append(done.branch)
    for topic in topics:
        merge_topic(pair, topic)


@pytest.fixture
def beside(pair):
    """Ada retired the rule and Bob added work that cites it, in two pull requests; Bob's landed second."""
    _retires(pair["ada"], "ada")
    made = _adds(pair["bob"], "bob")
    _lands_beside(pair, "ada", "bob")
    return pair, made


def _combined(project, monkeypatch, capsys, *args: str) -> dict:
    monkeypatch.chdir(project)
    code = main(["criterion", "combined", "--json", *args])
    said = json.loads(capsys.readouterr().out)
    assert code == 0 and schema_check.problems(said, COMBINED) == []
    return said


def test_who_landed_second_opens_the_case_with_their_next_push(beside):
    both, made = beside
    _rewrite(load(both["bob"]), "Some text.", "More text.", "bob")
    (told,) = _land(both, "bob").together
    assert told["entities"] == [made, RULE] and told["case"] == _cases(both["bob"])[0].id
    _names_both(both["bob"], made)
    assert cr.dirty(load(both["bob"]).root) == []
    _rewrite(load(both["bob"]), "More text.", "Yet more.", "bob")
    assert _land(both, "bob").together == [] and len(_cases(both["bob"])) == 1


def test_who_landed_first_opens_none_with_a_push(beside):
    both, _ = beside
    _rewrite(load(both["ada"]), "Some text.", "More text.", "ada")
    assert _land(both, "ada").together == [] and _cases(both["ada"]) == []


def test_a_sync_tells_it_and_the_next_push_still_opens_the_case(beside, monkeypatch, capsys):
    both, made = beside
    monkeypatch.chdir(both["bob"])
    assert main(["criterion", "sync"]) == 0
    said = capsys.readouterr().out
    assert "wrong together since merge" in said and made in said and "--open" in said
    assert main(["criterion", "sync"]) == 0 and "wrong together" not in capsys.readouterr().out
    _rewrite(load(both["bob"]), "Some text.", "More text.", "bob")
    assert len(_land(both, "bob").together) == 1


def test_anyone_lists_them_and_opens_the_case(beside, monkeypatch, capsys):
    both, made = beside
    cr.sync(load(both["ada"]))
    (one,) = _combined(both["ada"], monkeypatch, capsys)["found"]
    assert one["entities"] == [made, RULE] and one["case"] is None and _cases(both["ada"]) == []
    (told,) = _combined(both["ada"], monkeypatch, capsys, "--open", "--as", "ada")["found"]
    (case,) = _cases(both["ada"])
    assert told["case"] == case.id and "bob" in case.get("Proposer").lower()
    _names_both(both["ada"], made)
    assert j.unjournaled(load(both["ada"])) == []
    assert _combined(both["ada"], monkeypatch, capsys)["found"] == []  # a case names it


def test_what_was_put_right_since_is_not_told(beside, monkeypatch, capsys):
    both, _ = beside
    dep = load(both["ada"])
    cr.sync(dep)
    text = (dep.root / RULES).read_text(encoding="utf-8")
    _journaled(both["ada"], "ada", RULES, text.replace(*reversed(RETIRE)))
    assert _combined(both["ada"], monkeypatch, capsys)["found"] == []


def test_a_merge_with_nothing_beside_it_is_not_looked_at(pair, monkeypatch, capsys):
    """One pull request after another, each from what the last one left; and a commit nobody knows is no limit."""
    _retires(pair["ada"], "ada")
    _land(pair, "ada")
    root = load(pair["ada"]).root
    shared = cr.out(root, "rev-parse", "origin/criterion")
    cr.sync(load(pair["ada"]))
    assert (
        combined.merges(root, "HEAD")
        == []
        == combined.merges(root, "HEAD", shared)
        == combined.merges(root, "HEAD", "0" * 40)
    )
    assert _combined(pair["ada"], monkeypatch, capsys) == {"found": [], "merges_left_out": 0}


def test_a_run_on_github_warns_and_does_not_fail(beside, monkeypatch, capsys):
    both, made = beside
    cr.sync(load(both["ada"]))
    monkeypatch.chdir(both["ada"])
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert main(["criterion", "combined", "--since", "0" * 40]) == 0
    assert capsys.readouterr().out.startswith("::warning::fine alone, wrong together") and made


# --- the check itself


def test_the_case_names_the_author_where_git_checks_out_other_line_endings(pair, monkeypatch):
    """Windows: the file on disk holds CRLF, git and the journal the LF version, whose author the case names."""
    for name, value in {"COUNT": "1", "KEY_0": "core.autocrlf", "VALUE_0": "true"}.items():
        monkeypatch.setenv(f"GIT_CONFIG_{name}", value)
    _retires(pair["ada"], "ada")
    made = _adds(pair["bob"], "bob")
    _land(pair, "ada")
    _land(pair, "bob")
    (case,) = _cases(pair["bob"])
    assert b"\r\n" in (load(pair["bob"]).root / RULES).read_bytes()
    assert "by ada" in case.get("Baseline").lower() and "the shared branch" not in case.get("Baseline")
    _names_both(pair["bob"], made)


def test_the_criterion_is_only_read(tmp_path):
    """A side is a copy: what differs there is never written through to the criterion's own files."""
    dep = load(make_project(tmp_path))
    rules, item = dep.root / RULES, dep.root / "items" / "ITEM-000001-first-item.md"
    active = rules.read_bytes()
    rules.write_bytes(active.replace(*(t.encode("utf-8") for t in RETIRE)))
    before = {p: p.read_bytes() for p in dep.root.rglob("*") if p.is_file()}
    path = item.relative_to(dep.root).as_posix()
    met = combination.Combination(dep, {path: None}, {RULES: active})
    assert [(p.entity, p.about) for p in met.problems if p.code == "retired-target"] == [(ITEM_ID, (RULE,))]
    assert {p: p.read_bytes() for p in dep.root.rglob("*") if p.is_file()} == before
