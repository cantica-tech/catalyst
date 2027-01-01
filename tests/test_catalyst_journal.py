from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

import schema_check
from catalyst import journal as j
from catalyst.__main__ import main
from catalyst.deployment import load
from catalyst_fixtures import USERID, make_project, write


def req(files, **kw):
    base = dict(
        command="/status",
        action="update",
        artifact=f"ITEM-000001-{USERID}",
        targets=[f"br-AUTH-000001-{USERID}"],
        intent=["close the item"],
        files=files,
        actor="ada",
    )
    base.update(kw)
    return j.AppendRequest(**base)


def entries(dep):
    return [e for _, e, _ in j.read(dep)]


@pytest.fixture
def project(tmp_path, monkeypatch):
    project = make_project(tmp_path, git=True)
    monkeypatch.chdir(project)
    return project


def item(project: Path) -> Path:
    return project / ".criterion" / "items" / "ITEM-000001-first-item.md"


def test_append_records_real_hashes_and_pins(project):
    dep = load(project)
    before = j.head_blob(dep.root, "items/ITEM-000001-first-item.md")
    item(project).write_text(
        item(project).read_text(encoding="utf-8").replace("| Open |", "| Done |"), encoding="utf-8"
    )
    entry = j.append(dep, req([".criterion/items/ITEM-000001-first-item.md"]))
    f = entry["files"][0]
    assert f["path"] == ".criterion/items/ITEM-000001-first-item.md"
    assert f["before"] == before
    assert f["after"] == j.git(dep.root, "hash-object", "items/ITEM-000001-first-item.md")
    assert entry["writer"].startswith("catalyst/")
    assert entry["timestamp"].endswith("Z") and len(entry["timestamp"]) == 20
    assert f["after"] in j.pinned(dep.root)


def test_pins_read_from_a_project_below_the_repository_top(project):
    """A project in a subfolder of its repository (a monorepo) sees the pins
    at the tree's top level: `ls-tree` lists only the current subfolder
    unless told `--full-tree`."""
    dep = load(project)
    write(project / "scratch.txt", "pinned\n")
    sha = j.append(dep, req(["scratch.txt"], action="create"))["files"][0]["after"]
    sub = project / "app"
    sub.mkdir()
    assert sha in j.pinned(sub)
    assert j.pin(sub, {sha}) == 0  # already pinned: nothing new, nothing dropped


def test_an_empty_or_directory_file_is_refused(project):
    dep = load(project)
    for files, message in (
        ([""], "names no file"),
        (["."], "is a directory"),
        ([".criterion/items"], "is a directory"),
    ):
        with pytest.raises(j.JournalError, match=message):
            j.append(dep, req(files))
    assert entries(dep) == []


def test_before_chains_from_the_previous_entry(project):
    dep = load(project)
    path = ".criterion/items/ITEM-000001-first-item.md"
    item(project).write_text(item(project).read_text(encoding="utf-8") + "\nmore\n", encoding="utf-8")
    first = j.append(dep, req([path]))
    item(project).write_text(item(project).read_text(encoding="utf-8") + "\nand more\n", encoding="utf-8")
    second = j.append(dep, req([path]))
    assert second["files"][0]["before"] == first["files"][0]["after"]
    assert [i for i in j.verify(dep) if not i.legacy] == []


def test_project_files_are_hashed_into_the_project_repo(project):
    dep = load(project)
    write(project / "src" / "app.py", "print('hi')\n")
    entry = j.append(dep, req(["src/app.py"], action="create"))
    f = entry["files"][0]
    assert f == {"path": "src/app.py", "before": None, "after": j.git(project, "hash-object", "src/app.py")}
    assert j.blob_exists(project, f["after"])


def test_unchanged_file_is_refused(project):
    dep = load(project)
    with pytest.raises(j.JournalError, match="unchanged"):
        j.append(dep, req([".criterion/items/ITEM-000001-first-item.md"]))
    assert j.append(dep, req([".criterion/items/ITEM-000001-first-item.md"], allow_unchanged=True))


def test_a_path_that_never_existed_is_named_missing_not_unchanged(project):
    dep = load(project)
    for allow in (False, True):
        with pytest.raises(j.JournalError, match="does not exist") as err:
            j.append(dep, req(["items/ITEM-000001-first-item.md"], allow_unchanged=allow))
    assert ".criterion/items/" in str(err.value)


def test_action_and_intent_are_required(project):
    dep = load(project)
    with pytest.raises(j.JournalError, match="action"):
        j.append(dep, req(["src/x"], action="migrate"))
    with pytest.raises(j.JournalError, match="intent"):
        j.append(dep, req(["src/x"], intent=[" "]))


def test_deleted_file_has_null_after(project):
    dep = load(project)
    item(project).unlink()
    entry = j.append(dep, req([".criterion/items/ITEM-000001-first-item.md"], action="retire"))
    assert entry["files"][0]["after"] is None


def test_pins_survive_gc(project):
    dep = load(project)
    write(project / "scratch.txt", "never committed\n")
    sha = j.append(dep, req(["scratch.txt"], action="create"))["files"][0]["after"]
    subprocess.run(["git", "-C", str(project), "gc", "-q", "--prune=now"], check=True)
    assert j.blob_exists(project, sha)


def test_verify_ignores_operating_system_noise_journaled_by_mistake(project):
    """RM-000044: a `.DS_Store` once journaled is rewritten by Finder at will;
    `verify` never reports it unjournaled, as `check` never reports it unrecorded."""
    dep = load(project)
    noise = project / ".criterion" / ".DS_Store"
    noise.write_bytes(b"\0v1")
    j.append(dep, req([".criterion/.DS_Store"]))
    noise.write_bytes(b"\0v2, rewritten by Finder")
    assert [i.code for i in j.verify(dep) if i.code == "unjournaled"] == []


def test_verify_flags_unjournaled_edits_and_chain_breaks(project):
    dep = load(project)
    path = ".criterion/items/ITEM-000001-first-item.md"
    item(project).write_text("v2\n", encoding="utf-8")
    j.append(dep, req([path]))
    item(project).write_text("v3, not journaled\n", encoding="utf-8")
    assert [(i.level, i.code) for i in j.verify(dep)] == [("error", "unjournaled")]
    # a hand-written CLI-looking entry that breaks the chain
    bad = {
        "timestamp": j.now(),
        "actor": "ada",
        "command": "x",
        "action": "update",
        "artifact": "x",
        "targets": [],
        "intent": ["x"],
        "writer": "catalyst/0",
        "files": [{"path": path, "before": "0" * 40, "after": None}],
    }
    j.write(dep, bad)
    codes = {i.code for i in j.verify(dep) if i.level == "error"}
    assert {"chain", "missing-blob"} <= codes


def test_legacy_entries_only_warn(project):
    dep = load(project)
    legacy = {
        "timestamp": "2026-01-01T00:00:00Z",
        "actor": "Ada",
        "command": "x",
        "action": "update",
        "artifact": "x",
        "targets": [],
        "intent": ["x"],
        "files": [{"path": "items/ITEM-000001-first-item.md", "before": None, "after": "1" * 40}],
    }
    (dep.root / j.LEGACY).write_text(json.dumps(legacy) + "\n", encoding="utf-8")
    issues = j.verify(dep)
    assert issues and all(i.level == "warning" and i.legacy for i in issues)


def test_normalise_legacy_paths(project):
    dep = load(project)
    assert j.normalise(dep, "criterion:rules/rules.md") == ".criterion/rules/rules.md"
    assert j.normalise(dep, "app:src/x.py") == "src/x.py"
    assert j.normalise(dep, "other-repo:LICENSE") == "other-repo:LICENSE"
    assert j.normalise(dep, "items/items.md") == ".criterion/items/items.md"
    assert j.normalise(dep, "app.catalyst") == "app.catalyst"


def test_a_moved_project_keeps_its_own_repository_prefixed_paths(project, tmp_path, monkeypatch):
    """BUG-000067: a legacy `app:` path names the project by the name its pointer records, so it stays the
    project's own file after the folder is moved to one of another name."""
    moved = tmp_path / "app-core"
    monkeypatch.chdir(tmp_path)  # Windows renames no folder a process is in
    project.rename(moved)
    monkeypatch.chdir(moved)
    dep = load(moved)
    assert j.normalise(dep, "app:src/x.py") == "src/x.py"  # the recorded name
    assert j.normalise(dep, "app-core:src/x.py") == "src/x.py"  # the folder's
    assert j.normalise(dep, "other-repo:LICENSE") == "other-repo:LICENSE"


def test_canonical_path_through_symlink(tmp_path, monkeypatch):
    project = make_project(tmp_path)
    real = tmp_path / "agent-space" / ".criterion"
    real.parent.mkdir()
    shutil.move(str(project / ".criterion"), str(real))
    (project / ".criterion").symlink_to(real)
    dep = load(project)
    monkeypatch.chdir(project)
    assert j.canonical(dep, ".criterion/items/items.md") == ".criterion/items/items.md"
    assert j.canonical(dep, str(real / "items" / "items.md")) == ".criterion/items/items.md"
    with pytest.raises(j.JournalError, match="outside"):
        j.canonical(dep, str(tmp_path / "elsewhere.txt"))


def test_restore_materialises_state_at_a_time(project, tmp_path):
    dep = load(project)
    path = ".criterion/items/ITEM-000001-first-item.md"
    item(project).write_text("version one\n", encoding="utf-8")
    t1 = j.append(dep, req([path], timestamp="2026-05-01T00:00:00Z"))["timestamp"]
    item(project).write_text("version two\n", encoding="utf-8")
    j.append(dep, req([path], timestamp="2026-06-01T00:00:00Z"))
    restored, missing = j.restore(dep, t1, tmp_path / "side")
    assert missing == [] and restored == [path]
    assert (tmp_path / "side" / path).read_text(encoding="utf-8") == "version one\n"
    with pytest.raises(j.JournalError, match="not an empty directory"):
        j.restore(dep, t1, tmp_path / "side")


def test_restore_before_a_files_first_entry_uses_its_before(project, tmp_path):
    """A file first journaled after the timestamp is restored as its first
    entry's `before`: the content it had until that change."""
    dep = load(project)
    path = ".criterion/items/ITEM-000001-first-item.md"
    original = item(project).read_text(encoding="utf-8")
    item(project).write_text("changed later\n", encoding="utf-8")
    entry = j.append(dep, req([path], timestamp="2026-06-01T00:00:00Z"))
    assert entry["files"][0]["before"]
    restored, missing = j.restore(dep, "2026-05-01T00:00:00Z", tmp_path / "side")
    assert missing == [] and restored == [path]
    assert (tmp_path / "side" / path).read_text(encoding="utf-8") == original


def test_cli_append_verify_pin(project, capsys):
    item(project).write_text("changed\n", encoding="utf-8")
    assert (
        main(
            [
                "journal",
                "append",
                "--command",
                "/status",
                "--action",
                "status-change",
                "--artifact",
                f"ITEM-000001-{USERID}",
                "--intent",
                "mark done",
                "--file",
                ".criterion/items/ITEM-000001-first-item.md",
                "--json",
            ]
        )
        == 0
    )
    entry = json.loads(capsys.readouterr().out)
    assert entry["actor"] == "ada" and schema_check.problems(entry, schema_check.load("journal-entry")) == []
    assert main(["journal", "verify"]) == 0
    assert main(["journal", "pin"]) == 0
    assert (
        main(
            [
                "journal",
                "append",
                "--command",
                "x",
                "--action",
                "bogus",
                "--artifact",
                "x",
                "--intent",
                "x",
                "--file",
                "app.catalyst",
            ]
        )
        == 1
    )


def test_cli_entries_keep_their_canonical_paths(project):
    """A project file whose name also exists in the working copy (README.md
    in both) must not be re-read as the working-copy file."""
    dep = load(project)
    write(project / ".criterion" / "README.md", "working copy readme\n")
    write(project / "README.md", "project readme\n")
    entry = j.append(dep, req(["README.md"], action="create"))
    assert entry["files"][0]["path"] == "README.md"
    assert [i for i in j.verify(dep) if not i.legacy] == []
    assert j.last_after(dep)["README.md"] == entry["files"][0]["after"]


def test_duplicate_file_is_recorded_once(project):
    dep = load(project)
    item(project).write_text("changed\n", encoding="utf-8")
    entry = j.append(dep, req([".criterion/items/ITEM-000001-first-item.md", str(item(project))]))
    assert len(entry["files"]) == 1
    assert [i for i in j.verify(dep) if not i.legacy] == []


def test_timestamps_compare_as_times_not_strings(project, tmp_path):
    dep = load(project)
    path = ".criterion/items/ITEM-000001-first-item.md"
    item(project).write_text("at ten\n", encoding="utf-8")
    j.append(dep, req([path], timestamp="2026-09-27T10:00:00Z"))
    item(project).write_text("half a second later\n", encoding="utf-8")
    j.append(dep, req([path], timestamp="2026-09-27T10:00:00.500Z"))
    assert [i.code for i in j.verify(dep) if not i.legacy] == []
    j.restore(dep, "2026-09-27T12:00:00+02:00", tmp_path / "side")  # == 10:00:00Z
    assert (tmp_path / "side" / path).read_text(encoding="utf-8") == "at ten\n"
    with pytest.raises(j.JournalError, match="ISO 8601"):
        j.restore(dep, "yesterday", tmp_path / "other")


def test_restore_never_writes_outside_the_side_directory(project, tmp_path):
    dep = load(project)
    write(project / "src" / "x.py", "x\n")
    entry = j.append(dep, req(["src/x.py"], action="create"))
    evil = dict(entry, writer="catalyst/0", timestamp=j.now())
    evil["files"] = [{"path": "../escaped.txt", "before": None, "after": entry["files"][0]["after"]}]
    j.write(dep, evil)
    restored, missing = j.restore(dep, j.now(), tmp_path / "side")
    assert "../escaped.txt" in missing and not (tmp_path / "escaped.txt").exists()


def test_before_hash_in_a_subdirectory_project(tmp_path, monkeypatch):
    """The project root need not be the git top level (monorepo)."""
    mono = tmp_path / "mono"
    mono.mkdir()
    project = make_project(mono)  # mono/app
    from catalyst_fixtures import git_init

    git_init(mono)  # one repository above the project
    monkeypatch.chdir(project)
    dep = load(project)
    committed = j.git(mono, "rev-parse", "HEAD:app/app.catalyst")
    (project / "app.catalyst").write_text(
        (project / "app.catalyst").read_text(encoding="utf-8") + " ", encoding="utf-8"
    )
    assert j.append(dep, req(["app.catalyst"]))["files"][0]["before"] == committed


def test_tier_is_recorded_and_checked(project):
    dep = load(project)
    write(project / "README.md", "typo fixed\n")
    entry = j.append(dep, req(["README.md"], action="create", targets=[], tier="chore"))
    assert entry["tier"] == "chore"
    with pytest.raises(j.JournalError, match="tier"):
        j.append(dep, req(["README.md"], allow_unchanged=True, tier="epic"))


def test_blobs_written_after_a_verify_are_still_pinned(project):
    dep = load(project)
    j.verify(dep)  # warms the existence cache
    write(project / "fresh.txt", "new\n")
    sha = j.git(project, "hash-object", "fresh.txt")
    j.prefetch(project, {sha})  # cached as absent
    entry = j.append(dep, req(["fresh.txt"], action="create"))
    assert entry["files"][0]["after"] in j.pinned(project)


def test_missing_before_inherited_from_a_legacy_entry_only_warns(project):
    dep = load(project)
    legacy = {
        "timestamp": "2026-01-01T00:00:00Z",
        "actor": "x",
        "command": "x",
        "action": "update",
        "artifact": "x",
        "targets": [],
        "intent": ["x"],
        "files": [{"path": "items/ITEM-000001-first-item.md", "before": None, "after": "1" * 40}],
    }
    (dep.root / j.LEGACY).write_text(json.dumps(legacy) + "\n", encoding="utf-8")
    item(project).write_text("current\n", encoding="utf-8")
    j.append(dep, req([".criterion/items/ITEM-000001-first-item.md"]))
    assert [i for i in j.verify(dep) if i.level == "error"] == []


def test_check_warns_about_new_unjournaled_product_files(project):
    from catalyst.check import unrecorded_changes

    dep = load(project)
    write(project / "src" / "new.py", "x = 1\n")
    assert unrecorded_changes(dep) == ["src/new.py"]
    j.append(dep, req(["src/new.py"], action="create", tier="feature"))
    assert unrecorded_changes(dep) == []


def test_creating_the_pin_ref_is_announced_once(project, capsys):
    dep = load(project)
    write(project / "src" / "a.py", "a\n")
    j.append(dep, req(["src/a.py"], action="create"))
    err = capsys.readouterr().err
    assert f"created {j.PIN_REF} in {project}" in err
    write(project / "src" / "a.py", "b\n")
    j.append(dep, req(["src/a.py"]))
    assert j.PIN_REF not in capsys.readouterr().err


def test_revisions_and_object_ids_never_reach_git_as_options():
    with pytest.raises(ValueError):
        j.revisions(["HEAD", "--output=x"])
    assert j.revisions(["A..B", "^c"]) == ["A..B", "^c"]
    assert j.object_id("a" * 40) and not j.object_id("--batch") and not j.object_id("A" * 40)
    assert not j.blob_exists(Path(), "-p")


def test_restore_defaults_to_a_side_directory_outside_the_project(project, tmp_path, monkeypatch, capsys):
    import tempfile

    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path / "tmp"))
    dep = load(project)
    path = ".criterion/items/ITEM-000001-first-item.md"
    item(project).write_text("version one\n", encoding="utf-8")
    j.append(dep, req([path], timestamp="2026-05-01T00:00:00Z"))
    assert main(["journal", "restore", "2026-05-02T00:00:00Z"]) == 0
    side = tmp_path / "tmp" / "journal-restore-20260502T000000Z"
    assert str(side) in capsys.readouterr().out
    assert (side / path).read_text(encoding="utf-8") == "version one\n"


def test_a_change_whose_tier_needs_an_artifact_names_one(project):
    dep = load(project)
    path = ".criterion/items/ITEM-000001-first-item.md"
    item(project).write_text("changed\n", encoding="utf-8")
    with pytest.raises(j.JournalError, match="a fix change serves an artifact"):
        j.append(dep, req([path], artifact="a cleanup", targets=[], tier="fix"))
    j.append(dep, req([path], artifact=f"ITEM-000001-{USERID}", targets=[], tier="fix"))  # an artifact ID
    item(project).write_text("changed again\n", encoding="utf-8")
    j.append(dep, req([path], artifact="a cleanup", tier="feature"))  # it targets a rule
    item(project).write_text("changed a third time\n", encoding="utf-8")
    j.append(dep, req([path], artifact="a cleanup", targets=[], tier="chore"))  # needs none


def test_an_unknown_command_is_warned_about_and_still_journaled(tmp_path, capsys):
    """R4.8: `--command` names a command the deployment has; another is a warning, the entry still written."""
    from catalyst.deployment import load
    from catalyst.init import init
    from test_catalyst_init import request

    req = request(tmp_path)
    init(req)
    dep = load(req.project)
    assert j.command_known(dep, "/check-rules") and j.command_known(dep, "check-rules")
    assert j.command_known(dep, "catalyst status set") and j.command_known(dep, "chore")
    assert not j.command_known(dep, "/implement")
    (req.project / "notes.md").write_text("x\n", encoding="utf-8")
    args = ["--project", str(req.project), "journal", "append", "--command", "/implement", "--action", "update"]
    notes = str(req.project / "notes.md")
    args += ["--artifact", "notes", "--intent", "a note", "--file", notes, "--tier", "chore", "--as", "ada"]
    assert main(args) == 0
    assert "'/implement' is not a command of this deployment" in capsys.readouterr().err


def test_a_write_starts_a_few_programs_however_long_the_journal(project, monkeypatch):
    """Each git call costs a write tens of milliseconds, and many writes follow one another (a triage makes two for each
    finding). It looks up none of the blobs the journal names, and reads the pins once."""
    dep = load(project)
    for n in range(3):
        write(project / "again.txt", f"{n}\n")
        j.append(dep, req(["again.txt"], action="update" if n else "create"))
    write(project / "again.txt", "last\n")
    started = []
    real = subprocess.Popen

    class Counted(real):
        def __init__(self, args, *more, **kw):
            started.append(args)
            super().__init__(args, *more, **kw)

    monkeypatch.setattr(subprocess, "Popen", Counted)
    j.append(dep, req(["again.txt"]))
    said = [" ".join(map(str, a)) for a in started]
    assert not [s for s in said if "--batch-check" in s], said
    assert len([s for s in said if "ls-tree" in s]) == 1, said
    assert len(said) <= 7, said


def test_pins_another_writer_adds_meanwhile_are_kept(project, monkeypatch):
    """The ref moves between reading the pins and writing them: the write is tried again on what is there now."""
    dep = load(project)
    write(project / "a.txt", "a\n")
    first = j.append(dep, req(["a.txt"], action="create"))["files"][0]["after"]
    other, mine = (j.git(project, "hash-object", "-w", "--stdin", input=text) for text in ("other\n", "mine\n"))
    real, raced = j.git, []

    def racing(repo, *args, **kw):
        if args[0] == "mktree" and not raced:
            raced.append(True)
            assert j.pin(project, {other}) == 1  # the other writer, whole
        return real(repo, *args, **kw)

    monkeypatch.setattr(j, "git", racing)
    assert j.pin(project, {mine}) == 1
    assert {first, other, mine} <= j.pinned(project)
