"""Two contributors sharing one deployment through a criterion remote, on real
git: publish (create), join, concurrent work through topic branches and
merges, union-merged journal, regenerated indexes, integrity, conflicts,
and a sync that never loses local work."""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

from catalyst import criterion as cr, journal as j
from catalyst.__main__ import main
from catalyst.corpus import load_corpus
from catalyst.deployment import load
from catalyst.ids import next_entity_id
from catalyst.indexes import regenerate
from catalyst_fixtures import USERID, artifact, git_init, journal_entries, make_project, write

BOB_ID = "Bb4xR9pQ"
NO_CHECK = lambda dep: ""  # structural checks are covered elsewhere


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout.strip()


@pytest.fixture(autouse=True)
def allow_file_submodules(monkeypatch):
    # git refuses file:// submodules by default since 2.38.1
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "protocol.file.allow")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "always")


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Ada's project published as a submodule; Bob's clone joined."""
    remote = tmp_path / "criterion.git"
    product = tmp_path / "product.git"
    for bare in (remote, product):
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    project = make_project(tmp_path / "ada")
    users = project / ".criterion" / "IAM" / "users" / "users.json"
    data = json.loads(users.read_text(encoding="utf-8"))
    data["users"].append({"name": "Bob", "git_username": "bob", "roles": ["Admin"], "active": True, "userid": BOB_ID})
    users.write_text(json.dumps(data), encoding="utf-8")
    agent = tmp_path / "ada-agent" / ".criterion"
    agent.parent.mkdir()
    shutil.move(str(project / ".criterion"), str(agent))
    (project / ".criterion").symlink_to(agent)
    git_init(agent)
    git_init(project)
    monkeypatch.chdir(project)
    ada = load_corpus(load(project)).user("Ada Lovelace")  # two people: the CLI's resolved signer
    steps = cr.create(load(project), str(remote), "criterion", cr.CI_TEMPLATE, signer=ada)
    git(project, "commit", "-q", "-m", "share the deployment")
    git(project, "remote", "add", "origin", str(product))
    git(project, "push", "-q", "origin", "HEAD:refs/heads/main")
    bob = tmp_path / "bob" / "app"
    subprocess.run(["git", "clone", "-q", "-b", "main", str(product), str(bob)], check=True)
    for r in (bob,):
        git(r, "config", "user.name", "Bob")
        git(r, "config", "user.email", "bob@example.com")
    cr.join(bob, signer={"name": "Bob", "git_username": "bob"})
    for wc, name in ((bob / ".criterion", "Bob"), (project / ".criterion", "Ada Lovelace")):
        git(wc, "config", "user.name", name)
        git(wc, "config", "user.email", f"{name.split()[0].lower()}@example.com")
    return {"remote": remote, "ada": project, "bob": bob, "steps": steps, "tmp": tmp_path}


def add_item(project: Path, as_user: str, title: str) -> str:
    dep = load(project)
    corpus = load_corpus(dep)
    signer = corpus.user(as_user)
    art_id = next_entity_id(dep, corpus, "ITEM", signer)
    name = f"{art_id.rsplit('-', 1)[0]}-{title.lower().replace(' ', '-')}.md"
    write(
        dep.root / "items" / name,
        artifact(
            art_id,
            title,
            {
                "ID": f"`{art_id}`",
                "Status": "Open",
                "Targets": f"`br-AUTH-000001-{USERID}`",
                "Domain": "`AUTH`",
                "Signed-off-by": signer["name"],
            },
        ),
    )
    regenerate(dep, load_corpus(dep))
    j.append(
        dep,
        j.AppendRequest(
            command="/create-item",
            action="create",
            artifact=art_id,
            targets=[f"br-AUTH-000001-{USERID}"],
            intent=[f"add {title}"],
            files=[str(dep.root / "items" / name), str(dep.root / "items" / "items.md")],
            actor=signer["git_username"],
        ),
    )
    return art_id


def merge_topic(world, topic: str) -> str:
    """What GitHub does when a pull request is merged."""
    merger = world["tmp"] / f"merger-{topic.replace('/', '-')}"
    subprocess.run(["git", "clone", "-q", "-b", "criterion", str(world["remote"]), str(merger)], check=True)
    git(merger, "config", "user.name", "GitHub")
    git(merger, "config", "user.email", "gh@example.com")
    git(merger, "merge", "-q", "--no-ff", f"origin/{topic}", "-m", f"Merge {topic}")
    git(merger, "push", "-q", "origin", "criterion")
    return git(merger, "rev-parse", "HEAD")


def push(world, who: str, message: str, **kw):
    project = world[who]
    dep = load(project)
    signer = load_corpus(dep).user(who)
    return cr.push(dep, signer, message, open_pr=False, checker=kw.get("checker", NO_CHECK))


def test_create_publishes_and_makes_a_submodule(world):
    ada = world["ada"]
    assert cr.is_submodule(ada)
    assert (ada / ".criterion").is_dir() and not (ada / ".criterion").is_symlink()
    pointer = json.loads((ada / "app.catalyst").read_text(encoding="utf-8"))
    assert "repoed" not in pointer and pointer["criterion_branch"] == "criterion"
    attrs = (ada / ".criterion" / ".gitattributes").read_text(encoding="utf-8")
    assert "development/journal.jsonl merge=union" in attrs and "items/items.md merge=union" in attrs
    assert (ada / ".criterion" / cr.CI_WORKFLOW).is_file()
    entries = journal_entries(ada / ".criterion")
    created = [e for e in entries if e["command"] == "catalyst criterion create"]
    assert {f["path"] for f in created[0]["files"]} == {".criterion/.gitattributes", f".criterion/{cr.CI_WORKFLOW}"}
    assert {f["path"] for f in created[1]["files"]} == {"app.catalyst", ".gitmodules", ".gitignore"}
    assert "/.criterion" not in (ada / ".gitignore").read_text(encoding="utf-8")
    # the product commit pins the rules version
    assert git(ada, "ls-tree", "HEAD", ".criterion").split()[1] == "commit"


def test_join_checks_out_the_shared_branch(world):
    bob = world["bob"] / ".criterion"
    assert (bob / "items" / "items.md").is_file()
    assert git(bob, "symbolic-ref", "--short", "HEAD") == "criterion"


def test_concurrent_work_merges_without_losing_anything(world):
    a_item = add_item(world["ada"], "ada", "Ada thing")
    b_item = add_item(world["bob"], "bob", "Bob thing")
    assert a_item == f"ITEM-000002-{USERID}" and b_item == f"ITEM-000002-{BOB_ID}"  # same number, different signer
    a = push(world, "ada", "Ada adds an item")
    merge_topic(world, a.branch)
    b = push(world, "bob", "Bob adds an item")  # rebases onto Ada's merged work
    assert b.commits >= 1
    merged = merge_topic(world, b.branch)
    wc = world["bob"] / ".criterion"
    git(wc, "fetch", "-q", "origin")
    assert cr.integrity(wc, "origin/criterion") == []
    shared = cr.facts_at(wc, "origin/criterion")
    assert {a_item, b_item} <= shared.ids and {a_item, b_item} <= shared.rows
    entries = [json.loads(line) for line in shared.journal]
    assert sorted(e["actor"] for e in entries if e["command"] == "/create-item") == ["ada", "bob"]
    merge = [e for e in entries if e["command"] == "catalyst criterion push"]
    assert len(merge) == 1 and merge[0]["files"][0]["path"] == ".criterion/items/items.md"
    # Bob's rebased index lists both, in ID order
    index = subprocess.run(
        ["git", "-C", str(wc), "show", "origin/criterion:items/items.md"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout
    assert index.index("ITEM-000001") < index.index(a_item) and b_item in index
    assert merged
    # after syncing, the union-merged journal verifies: forks are warnings, not errors
    cr.sync(load(world["bob"]))
    issues = [i for i in j.verify(load(world["bob"])) if i.level == "error"]
    assert issues == []


def test_sync_refuses_local_work_then_fast_forwards(world):
    add_item(world["ada"], "ada", "Ada thing")
    a = push(world, "ada", "Ada adds an item")
    merge_topic(world, a.branch)
    bob = world["bob"]
    write(bob / ".criterion" / "scratch.md", "unsaved\n")
    with pytest.raises(cr.CriterionError, match="uncommitted"):
        cr.sync(load(bob))
    (bob / ".criterion" / "scratch.md").unlink()
    git(bob / ".criterion", "commit", "-q", "--allow-empty", "-m", "local only")
    with pytest.raises(cr.CriterionError, match="not on the remote"):
        cr.sync(load(bob))
    git(bob / ".criterion", "reset", "-q", "--hard", "HEAD~1")
    cr.sync(load(bob))
    assert f"ITEM-000002-{USERID}" in (bob / ".criterion" / "items" / "items.md").read_text(encoding="utf-8")


def test_a_real_conflict_stops_the_push(world):
    for who in ("ada", "bob"):
        f = world[who] / ".criterion" / "items" / "ITEM-000001-first-item.md"
        f.write_text(f.read_text(encoding="utf-8").replace("| Open |", f"| Done by {who} |"), encoding="utf-8")
    a = push(world, "ada", "Ada closes it")
    merge_topic(world, a.branch)
    wc = world["bob"] / ".criterion"
    with pytest.raises(cr.CriterionConflict) as exc:
        push(world, "bob", "Bob closes it too")
    assert "items/ITEM-000001-first-item.md" in exc.value.files
    assert "RECON" in str(exc.value)
    # nothing half-done: no rebase in progress, Bob's commit intact, nothing pushed
    assert not (Path(git(wc, "rev-parse", "--git-dir")) / "rebase-merge").exists()
    assert "Done by bob" in git(wc, "show", "HEAD:items/ITEM-000001-first-item.md")
    assert git(wc, "ls-remote", "--heads", "origin", "bob/*") == ""


def test_the_documented_way_to_withdraw_an_edit_publishes(world, monkeypatch):
    """The commands CLI.md gives after a push that stopped, run as they are written there."""
    kernel = Path(__file__).resolve().parents[1] / "framework" / "kernel"
    item, item_id = "items/ITEM-000001-first-item.md", f"ITEM-000001-{USERID}"
    for who in ("ada", "bob"):
        f = world[who] / ".criterion" / item
        f.write_text(f.read_text(encoding="utf-8").replace("Text.", f"Text by {who}."), encoding="utf-8")
        say = ("--command", "chore", "--action", "update", "--artifact", item_id, "--tier", "chore")
        args = ("journal", "append", *say, "--intent", "an edit by hand", "--file", str(f), "--as", who)
        assert main(["--project", str(world[who]), *args]) == 0
    merge_topic(world, push(world, "ada", "hers").branch)
    with pytest.raises(cr.CriterionConflict):
        push(world, "bob", "his")
    text = (kernel / "CLI.md").read_text(encoding="utf-8").split("**To withdraw a conflicting edit**")[1]
    by_hand, then = (block.split("```")[0].replace("\\\n", " ") for block in text.split("```sh\n")[1:3])
    names = {
        "<file>": item,
        "<copy>": (world["tmp"] / "mine.md").as_posix(),
        "<shared>": "criterion",
        "<ID>": item_id,
        "<why>": "withdrawn for the shared version",
        "<message>": "withdrawn",
    }

    def words(line: str) -> list[str]:
        for name, value in names.items():
            line = line.replace(name, value)
        return shlex.split(line, comments=True)

    monkeypatch.setenv("GIT_EDITOR", "true")
    codes = [subprocess.run(words(line), cwd=world["bob"] / ".criterion").returncode for line in by_hand.splitlines()]
    assert codes == [0, 1, 0, 0, 0]  # the rebase stops, as said
    templates = world["bob"] / ".criterion" / "reconciliations" / "templates"
    write(
        templates / "TEMPLATE-RECONCILIATION-v1.md",
        (kernel / "templates" / "reconciliation.template.md").read_text(encoding="utf-8"),
    )
    roles = {"roles": [{"name": "Admin", "actions": [], "reconciliation": "full"}]}  # Bob may propose
    write(world["bob"] / ".criterion" / "IAM" / "roles" / "roles.json", json.dumps(roles))
    monkeypatch.chdir(world["bob"])
    journal_it, propose, publish = (words(line)[1:] for line in then.splitlines())
    assert main([*journal_it, "--as", "bob"]) == 0
    assert main([*propose, "--as", "bob"]) == 0
    assert publish[:2] == ["share", "push"]
    errors = lambda dep: "\n".join(str(i) for i in j.verify(dep) if i.level == "error" and j.WC in i.message)
    done = push(world, "bob", "withdrawn", checker=errors)
    root = world["bob"] / ".criterion"
    assert done.commits and "Text by ada." in (root / item).read_text(encoding="utf-8")
    (proposed,) = (root / "reconciliations").glob("RECON-*.proposed")
    assert "Text by bob." in proposed.read_text(encoding="utf-8")


def test_failing_check_blocks_the_push(world):
    add_item(world["ada"], "ada", "Ada thing")
    with pytest.raises(cr.CriterionError, match="nothing was pushed"):
        push(world, "ada", "broken", checker=lambda dep: "ERROR chain dangling-ref")
    assert git(world["ada"] / ".criterion", "ls-remote", "--heads", "origin", "ada/*") == ""


def test_integrity_catches_a_merge_that_drops_a_journal_line(world):
    add_item(world["ada"], "ada", "Ada thing")
    a = push(world, "ada", "Ada adds an item")
    wc = world["ada"] / ".criterion"
    git(wc, "checkout", "-q", "criterion")
    git(wc, "merge", "-q", "--no-ff", "--no-commit", a.branch)
    for shard in (wc / "development" / "journal").rglob("*.jsonl"):
        shard.write_text("", encoding="utf-8")  # a bad merge resolution
    git(wc, "add", "-A")
    git(wc, "commit", "-q", "-m", "bad merge")
    problems = cr.integrity(wc)
    assert any("journal line" in p for p in problems)


def test_nothing_to_push(world):
    assert push(world, "bob", "no-op").commits == 0


def test_a_preview_git_cannot_read_fails_instead_of_showing_nothing(world, monkeypatch):
    """BUG-000046: an unread criterion is never "nothing to publish"."""
    (load(world["bob"]).root / "scratch.txt").write_text("x", encoding="utf-8")
    real = cr.run

    def failing(repo, *args, **kw):
        if args[:2] == ("rev-parse", "--git-dir"):
            return subprocess.CompletedProcess(args, 128, "", "fatal: not a git repository")
        return real(repo, *args, **kw)

    monkeypatch.setattr(cr, "run", failing)
    with pytest.raises(cr.CriterionError, match="nothing was published"):
        cr.preview(load(world["bob"]))


def test_a_push_that_commits_nothing_with_changes_left_fails(world, monkeypatch):
    """BUG-000046: changes the push did not see are never reported as a push of nothing."""
    (load(world["bob"]).root / "scratch.txt").write_text("x", encoding="utf-8")
    real, calls = cr.dirty, []

    def unseen_first(wc):
        calls.append(wc)
        return [] if len(calls) == 1 else real(wc)

    monkeypatch.setattr(cr, "dirty", unseen_first)
    with pytest.raises(cr.CriterionError, match=r"1 change\(s\) were not committed — nothing was pushed: scratch.txt"):
        push(world, "bob", "missed")


def test_status_and_protection_payload(world):
    st = cr.status(load(world["bob"]), fetch=True)
    assert st.mode == "submodule" and st.branch == "criterion" and st.ahead == 0
    with pytest.raises(cr.CriterionError, match="the git provider cannot do branch-protection"):
        cr.protect(load(world["bob"]), apply=False)


def test_journal_blobs_travel_with_the_repository(world):
    """A fresh clone must hold every blob the journal references: pins are
    shared on create/push and fetched on join/sync, merged by union."""
    add_item(world["ada"], "ada", "Ada thing")
    a = push(world, "ada", "Ada adds an item")
    merge_topic(world, a.branch)
    add_item(world["bob"], "bob", "Bob thing")  # Bob pins in parallel
    b = push(world, "bob", "Bob adds an item")
    merge_topic(world, b.branch)
    fresh = world["tmp"] / "carol"
    subprocess.run(["git", "clone", "-q", "-b", "criterion", str(world["remote"]), str(fresh)], check=True)
    cr.share_pins(fresh, publish=False)
    for entry in journal_entries(fresh):
        for f in entry["files"]:
            if f["after"] and f["path"].startswith(".criterion/"):
                assert j.blob_exists(fresh, f["after"]), f["path"]
    remote_pins = subprocess.run(
        ["git", "-C", str(world["remote"]), "rev-list", "--parents", "-n", "1", "refs/catalyst/journal"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout.split()
    assert len(remote_pins) >= 2


def test_next_push_after_a_merged_pr_starts_a_new_topic(world):
    add_item(world["ada"], "ada", "First")
    first = push(world, "ada", "first")
    merge_topic(world, first.branch)
    subprocess.run(["git", "-C", str(world["remote"]), "branch", "-D", first.branch], check=True)
    add_item(world["ada"], "ada", "Second")
    second = push(world, "ada", "second")
    assert second.branch != first.branch and second.commits >= 1


def test_push_never_overwrites_someone_elses_commit_on_the_pr_branch(world):
    add_item(world["ada"], "ada", "Mine")
    a = push(world, "ada", "mine")
    reviewer = world["tmp"] / "reviewer"
    subprocess.run(["git", "clone", "-q", "-b", a.branch, str(world["remote"]), str(reviewer)], check=True)
    git(reviewer, "config", "user.name", "Rev")
    git(reviewer, "config", "user.email", "rev@example.com")
    git(reviewer, "commit", "-q", "--allow-empty", "-m", "suggestion")
    git(reviewer, "push", "-q", "origin", a.branch)
    suggestion = git(reviewer, "rev-parse", "HEAD")
    add_item(world["ada"], "ada", "More")
    with pytest.raises(cr.CriterionError, match="does not have"):
        push(world, "ada", "more")
    assert git(world["remote"], "rev-parse", a.branch) == suggestion


def test_create_rolls_back_when_the_submodule_step_fails(tmp_path, monkeypatch):
    remote = tmp_path / "r.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    project = make_project(tmp_path / "p")
    agent = tmp_path / "agent" / ".criterion"
    agent.parent.mkdir()
    shutil.move(str(project / ".criterion"), str(agent))
    (project / ".criterion").symlink_to(agent)
    git_init(agent)
    git_init(project)
    monkeypatch.chdir(project)
    real_run = cr.run

    def failing_submodule_add(repo, *args, **kw):
        if args[:2] == ("submodule", "add"):
            raise cr.CriterionError("git submodule add failed: network down")
        return real_run(repo, *args, **kw)

    monkeypatch.setattr(cr, "run", failing_submodule_add)
    before = (project / ".gitignore").read_text(encoding="utf-8")
    with pytest.raises(cr.CriterionError, match="nothing changed in the project"):
        cr.create(load(project), str(remote))
    assert (project / ".criterion").is_symlink() and (project / ".gitignore").read_text(encoding="utf-8") == before
    assert not cr.is_submodule(project)
    load(project)  # still a working deployment


def test_sync_refuses_to_reset_a_branch_holding_unpushed_commits(world):
    wc = world["bob"] / ".criterion"
    git(wc, "commit", "-q", "--allow-empty", "-m", "local work")
    git(wc, "checkout", "-q", "--detach", "origin/criterion")  # what submodule update does
    with pytest.raises(cr.CriterionError, match="not on the remote"):
        cr.sync(load(world["bob"]))
    assert "local work" in git(wc, "log", "-1", "--format=%s", "criterion")


def test_a_clean_three_way_merge_of_one_artifact_is_journaled(world):
    for who, old, new in (("ada", "# `ITEM", "# `ITEM"), ("bob", "Text.", "Text, edited by Bob.")):
        dep = load(world[who])
        f = dep.root / "items" / "ITEM-000001-first-item.md"
        text = f.read_text(encoding="utf-8")
        f.write_text(text.replace("| Open |", "| Done |") if who == "ada" else text.replace(old, new), encoding="utf-8")
        j.append(
            dep,
            j.AppendRequest(
                command="/edit",
                action="update",
                artifact="ITEM-000001",
                targets=[],
                intent=[f"{who} edits"],
                files=[str(f)],
                actor=who,
            ),
        )
    a = push(world, "ada", "status")
    merge_topic(world, a.branch)
    b = push(world, "bob", "text", checker=lambda dep: "\n".join(str(i) for i in j.verify(dep) if i.level == "error"))
    assert b.commits >= 1


def test_rules_index_is_not_union_merged():
    from catalyst.deployment import Deployment

    assert "rules/rules.md" not in cr.attribute_paths(
        Deployment(Path("/nonexistent"), Path("/nonexistent"), {}, None, {})
    )


def test_write_attributes_keeps_the_teams_own_lines(world):
    dep = load(world["ada"])
    attrs = dep.root / ".gitattributes"
    attrs.write_text("*.csv merge=union\n*.png binary\n" + attrs.read_text(encoding="utf-8"), encoding="utf-8")
    cr.write_attributes(dep)
    text = attrs.read_text(encoding="utf-8")
    assert "*.csv merge=union" in text and "*.png binary" in text
    assert text.count("development/journal.jsonl merge=union") == 1


def test_integrity_sees_files_with_quoted_names(world):
    wc = world["ada"] / ".criterion"
    name = "items/ITEM-000009-caf\u00e9 au lait.md"
    write(wc / name, artifact(f"ITEM-000009-{USERID}", "Cafe", {"ID": f"`ITEM-000009-{USERID}`"}))
    git(wc, "add", "-A")
    git(wc, "commit", "-q", "-m", "quoted name")
    assert f"ITEM-000009-{USERID}" in cr.facts_at(wc, "HEAD").ids
    git(wc, "rm", "-q", name)
    git(wc, "commit", "-q", "-m", "drop it")
    assert any("ITEM-000009" in p for p in cr.integrity(wc, "HEAD", ["HEAD~1"]))


def test_integrity_takes_a_rule_renamed_through_a_modules_aliases_as_kept(world):
    """BUG-000007: a module that takes its own namespace renames the
    meta-rules the kernel lent it; its `aliases:` say what each one is now."""
    wc = world["ada"] / ".criterion"
    handbook = wc / "rules" / "Rules-of-Rules.md"
    old, kept = f"rr-META-000021-{USERID}", f"rr-META-000022-{USERID}"
    write(handbook, f"# Handbook\n\n## 21. `{old}` Steps\n\nText.\n\n## 22. `{kept}` Tests\n\nText.\n")
    git(wc, "add", "-A")
    git(wc, "commit", "-q", "-m", "the kernel's numbers")
    write(handbook, f"# Handbook\n\n## 1. `rr-XY-000003-{USERID}` Steps\n\nText.\n")
    write(wc / "modules" / "xy" / "module.yaml", "id: xy\nnamespace: XY\naliases:\n  rr-META-021: rr-XY-003\n")
    git(wc, "add", "-A")
    git(wc, "commit", "-q", "-m", "the module's namespace")
    # the aliased one is still recorded; the one no alias covers is lost
    assert cr.integrity(wc, "HEAD", ["HEAD~1"]) == [
        f"{kept} (defined in {git(wc, 'rev-parse', '--short', 'HEAD~1')}) is missing"
    ]
    # an alias whose target is not recorded keeps nothing
    write(wc / "modules" / "xy" / "module.yaml", "id: xy\nnamespace: XY\naliases:\n  rr-META-021: rr-XY-009\n")
    git(wc, "add", "-A")
    git(wc, "commit", "-q", "-m", "an alias to nothing")
    assert any(old in p for p in cr.integrity(wc, "HEAD", ["HEAD~2"]))


def test_push_journals_a_refreshed_gitattributes(world):
    wc = world["ada"] / ".criterion"
    attrs = wc / ".gitattributes"
    attrs.write_text(
        attrs.read_text(encoding="utf-8") + "rules/rules.md merge=union\n", encoding="utf-8"
    )  # an older generated line
    git(wc, "commit", "-qam", "old attributes")
    add_item(world["ada"], "ada", "Thing")
    res = push(
        world, "ada", "thing", checker=lambda dep: "\n".join(str(i) for i in j.verify(dep) if i.level == "error")
    )
    assert res.commits >= 1 and "rules/rules.md" not in attrs.read_text(encoding="utf-8")


def test_dirty_keeps_the_first_path_whole(world):
    wc = world["bob"] / ".criterion"
    (wc / "DEPLOYMENT.md").write_text("changed\n", encoding="utf-8")
    assert "DEPLOYMENT.md" in cr.dirty(wc)


def test_sync_removes_merged_topic_branches(world):
    add_item(world["ada"], "ada", "Thing")
    a = push(world, "ada", "thing")
    merge_topic(world, a.branch)
    cr.sync(load(world["ada"]))
    assert a.branch not in git(world["ada"] / ".criterion", "branch", "--format=%(refname:short)")


# --- create without a URL: strictly local until push/sync/join is given one ---
@pytest.fixture
def solo(tmp_path, monkeypatch):
    """Ada's project with a local working copy (symlink, not yet a git
    repository) and a committed product repository."""
    remote = tmp_path / "criterion.git"
    product = tmp_path / "product.git"
    for bare in (remote, product):
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    project = make_project(tmp_path / "ada")
    agent = tmp_path / "ada-agent" / ".criterion"
    agent.parent.mkdir()
    shutil.move(str(project / ".criterion"), str(agent))
    (project / ".criterion").symlink_to(agent)
    git_init(project)
    git(project, "remote", "add", "origin", str(product))
    monkeypatch.chdir(project)
    return {"remote": remote, "product": product, "ada": project, "agent": agent, "tmp": tmp_path}


def test_create_without_a_url_stays_local(solo):
    project, agent = solo["ada"], solo["agent"]
    steps = cr.create(load(project), None, "shared", cr.CI_TEMPLATE)
    assert any("ask for its URL" in s for s in steps)
    assert (project / ".criterion").is_symlink() and not cr.is_submodule(project)
    assert git(agent, "symbolic-ref", "--short", "HEAD") == "shared"
    assert cr.remote_url(agent) is None and not cr.dirty(agent)
    assert (agent / ".gitattributes").is_file() and (agent / cr.CI_WORKFLOW).is_file()
    pointer = json.loads(next(project.glob("*.catalyst")).read_text(encoding="utf-8"))
    assert pointer["criterion_branch"] == "shared" and not pointer.get("catalyst_repo_url")
    assert next(project.glob("*.catalyst")).name in git(project, "diff", "--cached", "--name-only")
    st = cr.status(load(project))
    assert (st.mode, st.remote, st.branch) == ("local", None, "shared")
    with pytest.raises(cr.NeedsURL, match="--url"):
        cr.sync(load(project))
    signer = load_corpus(load(project)).user("Ada Lovelace")
    with pytest.raises(cr.NeedsURL):
        cr.push(load(project), signer, "x", open_pr=False, checker=NO_CHECK)
    with pytest.raises(cr.CriterionError, match="already a symlink|already has"):
        git(agent, "remote", "add", "origin", str(solo["remote"]))
        cr.create(load(project), None, "shared")


def test_the_first_push_with_a_url_publishes_then_pushes(solo):
    project = solo["ada"]
    cr.create(load(project), None, "shared", cr.CI_TEMPLATE)
    with pytest.raises(cr.NeedsURL):
        cr.ensure_remote(load(project), None)
    dep, steps = cr.ensure_remote(load(project), str(solo["remote"]))
    assert cr.is_submodule(project) and steps
    assert git(solo["remote"], "rev-parse", "--verify", "refs/heads/shared")
    signer = load_corpus(dep).user("Ada Lovelace")
    add_item(project, "Ada Lovelace", "After publishing")
    res = cr.push(dep, signer, "first shared change", open_pr=False, checker=NO_CHECK)
    assert res.commits >= 1 and res.branch.startswith("ada/")
    assert cr.ensure_remote(dep, "ignored")[1] == []  # already published: nothing asked


def test_join_asks_for_the_url_when_the_product_has_no_submodule(solo):
    project, tmp = solo["ada"], solo["tmp"]
    cr.create(load(project), None, "criterion", cr.CI_TEMPLATE)
    git(project, "commit", "-q", "-m", "version the working copy locally")
    git(project, "push", "-q", "origin", "HEAD:refs/heads/main")
    cr.ensure_remote(load(project), str(solo["remote"]))  # Ada publishes (her product change stays local)
    bob = tmp / "bob" / "app"
    subprocess.run(["git", "clone", "-q", "-b", "main", str(solo["product"]), str(bob)], check=True)
    with pytest.raises(cr.NeedsURL, match="no .criterion submodule"):
        cr.join(bob)
    cr.join(bob, str(solo["remote"]))
    assert cr.is_submodule(bob)
    assert git(bob / ".criterion", "symbolic-ref", "--short", "HEAD") == "criterion"
    pointer = json.loads(next(bob.glob("*.catalyst")).read_text(encoding="utf-8"))
    assert "repoed" not in pointer and pointer["catalyst_repo_url"] == str(solo["remote"])
    staged = git(bob, "diff", "--cached", "--name-only").split()
    assert ".gitmodules" in staged and ".criterion" in staged
    assert "/.criterion" not in (bob / ".gitignore").read_text(encoding="utf-8")
    last = journal_entries(bob / ".criterion")[-1]
    assert last["command"] == "catalyst criterion join"


def test_cli_names_url_when_it_cannot_ask(solo, capsys, monkeypatch):
    from catalyst.__main__ import main

    project = solo["ada"]
    assert main(["criterion", "create", "--branch", "shared"]) == 0
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
    assert main(["criterion", "sync"]) == 1
    assert "--url" in capsys.readouterr().err
    assert main(["criterion", "sync", "--url", str(solo["remote"])]) == 3  # INV-4: no assent, nothing published
    assert not cr.is_submodule(project) and "--yes" in capsys.readouterr().err
    assert main(["criterion", "sync", "--url", str(solo["remote"]), "--yes"]) == 0
    assert cr.is_submodule(project)
    assert "Published" in capsys.readouterr().out


def test_cli_asks_for_the_url_on_a_terminal(solo, capsys, monkeypatch):
    import sys as _sys

    from catalyst.__main__ import main

    project = solo["ada"]
    assert main(["criterion", "create"]) == 0
    monkeypatch.setattr(_sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda prompt="": "")
    assert main(["criterion", "sync"]) == 1  # empty answer: nothing changes
    assert "stays local" in capsys.readouterr().err and not cr.is_submodule(project)
    monkeypatch.setattr("builtins.input", lambda prompt="": str(solo["remote"]))
    assert main(["criterion", "sync"]) == 0
    assert cr.is_submodule(project)


# --- the product repository's journal pins travel with sync and push ---------
def _has_blob(repo: Path, sha: str) -> bool:
    return (
        subprocess.run(["git", "-C", str(repo), "cat-file", "-e", f"{sha}^{{blob}}"], capture_output=True).returncode
        == 0
    )


def _journal_product_file(world, name: str, text: str) -> str:
    """Ada journals a product file (never committed) and shares the product
    repository's pins; returns the blob only her clone has."""
    ada = world["ada"]
    write(ada / "src" / name, text)
    entry = j.append(
        load(ada),
        j.AppendRequest(
            command="/status",
            action="update",
            artifact=f"product file {name}",
            targets=[],
            intent=["a product change"],
            files=[str(ada / "src" / name)],
            actor="ada",
        ),
    )
    sha = next(f["after"] for f in entry["files"] if f["path"].endswith(name))
    cr.share_pins(ada)  # `catalyst journal pin --share`
    return sha


def test_sync_fetches_the_product_repositorys_pins(world):
    sha = _journal_product_file(world, "a.txt", "product content A\n")
    bob = world["bob"]
    assert not _has_blob(bob, sha)
    cr.sync(load(bob))
    assert _has_blob(bob, sha)


def test_push_fetches_the_product_repositorys_pins(world):
    sha = _journal_product_file(world, "b.txt", "product content B\n")
    bob = world["bob"]
    add_item(bob, "bob", "Bob thing")
    push(world, "bob", "Bob adds an item")
    assert _has_blob(bob, sha)


# --- the CI gate runs the base branch's checker, verified by hash -------------
def test_ci_gate_runs_the_checker_from_the_base_branch():
    ci = cr.CI_TEMPLATE
    assert "pull_request_target:" in ci  # the workflow itself comes from the base
    assert "ref: ${{ github.event.pull_request.base.sha || github.sha }}" in ci
    assert "path: gate" in ci and "path: change" in ci
    assert "persist-credentials: false" in ci and "contents: read" in ci
    assert "sha256sum --check --strict bin/catalyst.pyz.sha256" in ci
    run_lines = [line.strip() for line in ci.splitlines() if "--working-copy" in line]
    assert run_lines and all('"$GITHUB_WORKSPACE/gate/bin/catalyst.pyz"' in line for line in run_lines)
    assert "python3 bin/catalyst.pyz" not in ci  # never the copy under review
    assert "refs/pull/" in ci  # the merge result, as integrity needs


def test_create_and_push_record_the_checker_hash(solo):
    import hashlib

    project, agent = solo["ada"], solo["agent"]
    write(agent / "bin" / "catalyst.pyz", "pyz v1\n")
    cr.create(load(project), None, "criterion", cr.CI_TEMPLATE)
    recorded = (agent / cr.GATE_HASH).read_text(encoding="utf-8")
    assert recorded == hashlib.sha256(b"pyz v1\n").hexdigest() + "  bin/catalyst.pyz\n"
    assert not cr.dirty(agent)
    dep, _ = cr.ensure_remote(load(project), str(solo["remote"]))
    wc = project / ".criterion"
    write(wc / "bin" / "catalyst.pyz", "pyz v2\n")
    j.append(
        dep,
        j.AppendRequest(
            command="/sync-framework",
            action="update",
            artifact="CLI",
            targets=[],
            intent=["upgrade"],
            files=[str(wc / "bin" / "catalyst.pyz")],
            actor="ada",
        ),
    )
    signer = load_corpus(dep).user("Ada Lovelace")
    cr.push(dep, signer, "upgrade the CLI", open_pr=False, checker=NO_CHECK)
    assert (wc / cr.GATE_HASH).read_text(encoding="utf-8").startswith(hashlib.sha256(b"pyz v2\n").hexdigest())
    assert not cr.dirty(wc)


# --- git option injection ------------------------------------------------------
@pytest.mark.parametrize(
    "url", ["--upload-pack=touch pwned", "-u", "ext::sh -c touch% pwned", "", "https://example.com/a\nb"]
)
def test_hostile_urls_are_refused(solo, url):
    project = solo["ada"]
    with pytest.raises(cr.CriterionError, match="URL"):
        cr.create(load(project), url, "criterion", cr.CI_TEMPLATE)
    with pytest.raises(cr.CriterionError, match="URL"):
        cr.join(project, url) if url else cr.check_url(url)
    assert not (project / "pwned").exists() and not (solo["tmp"] / "pwned").exists()


@pytest.mark.parametrize("branch", ["--upload-pack=x", "-b", "a..b", "a b", ""])
def test_hostile_branches_are_refused(solo, branch):
    project = solo["ada"]
    with pytest.raises(cr.CriterionError, match="branch"):
        cr.create(load(project), None, branch, cr.CI_TEMPLATE)
    pointer = next(project.glob("*.catalyst"))
    data = json.loads(pointer.read_text(encoding="utf-8"))
    data["criterion_branch"] = branch or "-"
    pointer.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(cr.CriterionError, match="branch"):
        cr.shared_branch(load(project))


def test_ordinary_urls_are_accepted():
    for url in (
        "https://github.com/o/r.git",
        "ssh://git@host/o/r.git",
        "git@github.com:o/r.git",
        "file:///srv/r.git",
        "/srv/r.git",
        "../r.git",
        "C:\\repos\\r.git",
    ):
        assert cr.check_url(url) == url


def test_a_pull_request_that_could_not_be_opened_says_why(tmp_path, monkeypatch):
    """BUG-000009: the branch is pushed either way; the caller must be able
    to say that no pull request exists, and why. It goes through the
    provider (fw-STRUCTURE-000030): a plain git remote has no pull requests,
    a missing `gh` is said, and an open pull request from the branch is
    reused, never doubled."""
    from catalyst.providers import github

    assert cr.open_pull_request(tmp_path, "criterion", "topic", "t") == (
        None,
        "the git provider cannot do pull-requests",
    )
    monkeypatch.setattr(cr, "remote_url", lambda wc: "git@github.com:o/criterion.git")
    monkeypatch.setattr(github.shutil, "which", lambda name: None)
    assert cr.open_pull_request(tmp_path, "criterion", "topic", "t") == (None, "the GitHub CLI `gh` is not installed")
    monkeypatch.setattr(github.shutil, "which", lambda name: "/usr/bin/gh")
    calls = []

    def unreachable(cmd, **kw):
        calls.append(cmd[3:5])
        return subprocess.CompletedProcess(cmd, 1, "", "error connecting to api.github.com\n")

    monkeypatch.setattr(github.proc, "run", unreachable)
    assert cr.open_pull_request(tmp_path, "criterion", "topic", "t") == (None, "error connecting to api.github.com")
    assert calls == [["GET", "repos/o/criterion/pulls?state=open&head=o:topic"]]

    def answers(found):
        def run(cmd, **kw):
            calls.append(cmd[3:5])
            if cmd[3] == "GET":
                return subprocess.CompletedProcess(cmd, 0, json.dumps(found), "")
            assert json.loads(kw["input"])["head"] == "topic"
            return subprocess.CompletedProcess(cmd, 0, '{"number": 2, "html_url": "https://example.test/pr/2"}', "")

        return run

    calls.clear()
    monkeypatch.setattr(github.proc, "run", answers([{"number": 1, "html_url": "https://example.test/pr/1"}]))
    assert cr.open_pull_request(tmp_path, "criterion", "topic", "t") == ("https://example.test/pr/1", None)
    assert [c[0] for c in calls] == ["GET"]
    monkeypatch.setattr(github.proc, "run", answers([]))
    assert cr.open_pull_request(tmp_path, "criterion", "topic", "t") == ("https://example.test/pr/2", None)


def _solo(project, value=False):
    """The landing policy `open`, with `pull_requests` set to `value` (gate i, design 35 §4)."""
    from catalyst import landing

    doc = {**landing.policy("open"), "pull_requests": value}
    write(load(project).root / landing.LANDING, json.dumps(doc))


def test_with_no_pull_requests_a_push_lands_straight_on_the_shared_branch(world):
    """REQ-000125 Requirement 4: after the check, the batch fast-forwards the shared branch; no topic, no PR."""
    bob = world["bob"]
    _solo(bob)
    add_item(bob, "bob", "Solo work")
    pv = cr.preview(load(bob))
    said = pv.describe()
    assert pv.direct and "landed straight on criterion" in said and "topic branch" not in said
    res = push(world, "bob", "Bob lands alone")
    assert (res.direct, res.branch, res.pr) == (True, "criterion", None) and res.commits >= 1
    wc = load(bob).root
    assert git(wc, "symbolic-ref", "--short", "HEAD") == "criterion"
    assert git(wc, "rev-parse", "HEAD") == git(world["remote"], "rev-parse", "refs/heads/criterion")
    heads = git(world["remote"], "for-each-ref", "--format=%(refname:short)", "refs/heads/")
    assert heads.split() == ["criterion"]  # no topic branch was pushed
    assert git(wc, "branch", "--format=%(refname:short)").split() == ["criterion"]


def test_a_host_that_refuses_the_fast_forward_lands_nothing_and_says_why(world):
    hook = world["remote"] / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho 'protected branch: pull requests required' >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    bob = world["bob"]
    _solo(bob)
    add_item(bob, "bob", "Refused")
    before = git(world["remote"], "rev-parse", "refs/heads/criterion")
    with pytest.raises(cr.CriterionError, match=r"could not be fast-forwarded — nothing landed .*pull_requests: true"):
        push(world, "bob", "Bob tries to land")
    assert git(world["remote"], "rev-parse", "refs/heads/criterion") == before


def test_pull_requests_must_be_true_or_false_and_stay_on_when_malformed(world):
    from catalyst import landing

    bob = world["bob"]
    _solo(bob, "no")
    dep = load(bob)
    assert "IAM/landing.json: `pull_requests` is true or false" in landing.problems(dep)
    assert landing.pull_requests(dep) is True
    _solo(bob, True)
    assert landing.problems(load(bob)) == [] and not cr.preview(load(bob)).direct
