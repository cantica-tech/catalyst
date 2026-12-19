"""Changes made outside catalyst: detection, severity, the hook, trace,
check, report, and adoption (roadmap manual-changes, RM-000030..032)."""

from __future__ import annotations

import json
import subprocess

import pytest

import schema_check
from catalyst import journal as j, provider, unrecorded as u
from catalyst.__main__ import main
from catalyst.check import run as check_run
from catalyst.deployment import load
from catalyst.identity.provider import Whoami
from catalyst_fixtures import USERID, make_project, write


def git(repo, *args) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout.strip()


def set_pointer(project, **fields):
    p = project / "app.catalyst"
    data = json.loads(p.read_text(encoding="utf-8"))
    data.update(fields)
    p.write_text(json.dumps(data), encoding="utf-8")


def manual_commit(project, path="src/app.py", text="print('hi')\n", msg="Hand edit ITEM-000001"):
    write(project / path, text)
    git(project, "add", "-A")
    git(project, "commit", "-qm", msg)
    return git(project, "rev-parse", "HEAD")


def journaled_commit(project, path="src/lib.py", text="x = 1\n"):
    dep = load(project)
    write(project / path, text)
    j.append(
        dep,
        j.AppendRequest(
            command="/status",
            action="update",
            artifact=f"ITEM-000001-{USERID}",
            targets=[],
            intent=["agent work"],
            files=[path],
            actor="ada",
        ),
    )
    git(project, "add", path)
    git(project, "commit", "-qm", f"ITEM-000001: {path}")
    return git(project, "rev-parse", "HEAD")


def fresh_project(tmp_path, monkeypatch):
    """A project whose committed, journaled pointer sets the baseline."""
    p = make_project(tmp_path, git=True)
    set_pointer(p, format="1.0-rc")
    git(p, "commit", "-qam", "chore: format")
    monkeypatch.chdir(p)
    set_pointer(p, journal_since=git(p, "rev-parse", "HEAD"))
    # as a migration does: the pointer edit is journaled, then committed
    j.append(
        load(p),
        j.AppendRequest(
            command="/sync-framework",
            action="sync",
            artifact="baseline",
            targets=[],
            intent=["declare the baseline"],
            files=["app.catalyst"],
            actor="ada",
        ),
    )
    git(p, "commit", "-qam", "chore: declare the baseline")
    return p


@pytest.fixture
def proj(tmp_path, monkeypatch):
    return fresh_project(tmp_path, monkeypatch)


def test_level_follows_the_format_and_the_opt_in(proj):
    assert u.level(load(proj)) == "warning"  # 1.0-rc: the beta
    set_pointer(proj, format="1.0")
    assert u.level(load(proj)) == "error"  # after the beta
    set_pointer(proj, format="1.0-rc", strict_journal=True)
    assert u.level(load(proj)) == "error"  # opted in early
    set_pointer(proj, format=None, strict_journal=False)
    assert u.level(load(proj)) == "warning"


def test_manual_commit_is_detected_and_a_journaled_one_is_not(proj):
    journaled_commit(proj)
    sha = manual_commit(proj)
    found = u.since_baseline(load(proj))
    assert [c.sha for c in found] == [sha]
    assert [p for p, _, _ in found[0].changes] == ["src/app.py"]


def test_history_before_the_baseline_and_merges_are_not_checked(proj):
    manual_commit(proj)
    set_pointer(proj, journal_since=git(proj, "rev-parse", "HEAD"))
    assert u.since_baseline(load(proj)) == []
    git(proj, "checkout", "-qb", "side")
    journaled_commit(proj, "src/side.py")
    git(proj, "checkout", "-q", "-")
    journaled_commit(proj, "src/main.py")
    git(proj, "merge", "-q", "--no-edit", "side")
    assert u.since_baseline(load(proj)) == []


def test_no_baseline_means_history_is_not_checked(proj):
    manual_commit(proj)
    set_pointer(proj, journal_since=None)
    data = json.loads((proj / "app.catalyst").read_text(encoding="utf-8"))
    del data["journal_since"]
    (proj / "app.catalyst").write_text(json.dumps(data), encoding="utf-8")
    dep = load(proj)
    assert u.baseline(dep) is None and u.since_baseline(dep) == []
    assert any("declares no `journal_since`" in w for w in check_run(dep).warnings)


def test_empty_baseline_checks_the_whole_history(proj):
    set_pointer(proj, journal_since="")
    assert u.since_baseline(load(proj))  # the fixture's own commits were never journaled


def test_check_warns_in_the_beta_and_errors_after(proj):
    manual_commit(proj)
    report = check_run(load(proj))
    assert any("unrecorded-change" in w for w in report.warnings) and not any(
        "unrecorded-change" in e for e in report.errors
    )
    set_pointer(proj, format="1.0")
    # 1.0 is not a supported format yet: the format error comes first, the change is an error too
    report = check_run(load(proj))
    assert any("unrecorded-change" in e for e in report.errors)


def test_deletions_and_gitlinks(proj):
    journaled_commit(proj, "src/gone.py")
    (proj / "src" / "gone.py").unlink()
    git(proj, "commit", "-qam", "chore: remove by hand")
    found = u.since_baseline(load(proj))
    assert [(p, a) for p, _, a in found[0].changes] == [("src/gone.py", None)]


def test_adopt_records_the_commit_with_its_author(proj, capsys):
    sha = manual_commit(proj)
    assert main(["journal", "adopt", sha[:10], "--intent", "hand-written greeting", "--tier", "chore"]) == 0
    assert "adopted" in capsys.readouterr().out
    entry = [e for _, e, _ in j.read(load(proj)) if e and e.get("origin")][-1]
    # signed by the verified identity; the author is the registered user's git_username (BUG-000017, BUG-000044)
    assert entry["origin"] == "manual" and entry["commit"] == sha and entry["actor"] == "ada"
    assert entry["commit_author"] == "ada"
    assert entry["files"][0]["path"] == "src/app.py" and entry["files"][0]["before"] is None
    assert entry["tier"] == "chore" and entry["command"] == "/adopt"
    dep = load(proj)
    assert u.since_baseline(dep) == []
    assert [i for i in j.verify(dep) if i.level == "error"] == []
    assert main(["journal", "adopt", sha[:10], "--intent", "again"]) == 0
    assert "nothing to adopt" in capsys.readouterr().out


ISSUER = "https://id.example.com/realms/catalyst"
ALICE = Whoami(ISSUER, "sub-alice", "alice", "Alice Developer", roles=("developer",), grants=("cmd:*",))


@pytest.fixture
def signed(proj, monkeypatch):
    """`proj` pointing at catalyst-users, and a switch for who the provider says is logged in (BUG-000044)."""
    root = proj / ".criterion"
    write(root / "IAM" / "identity.json", json.dumps({"provider": "keycloak", "issuer": ISSUER}))
    roles = {"roles": [{"name": "Developer", "id": "developer", "actions": []}]}
    write(root / "IAM" / "roles" / "templates" / "TEMPLATE-ROLES-v9.json", json.dumps(roles))
    who = {"now": ALICE}

    def verify(doc, as_user=None, transport=None):
        if who["now"] is None:
            raise provider.ProviderError(f"no verified identity: not logged in to {ISSUER} (`catalyst identity login`)")
        return who["now"]

    monkeypatch.setattr(provider, "verify", verify)
    return proj, who


def test_adopt_signs_as_the_verified_identity_never_the_git_author(signed, capsys):
    project, _ = signed
    write(project / "src" / "theirs.py", "x = 1\n")
    git(project, "add", "-A")
    git(project, "-c", "user.name=Mallory", "-c", "user.email=m@x", "commit", "-qm", "chore: by hand")
    assert main(["journal", "adopt", "HEAD", "--intent", "kept", "--json"]) == 0
    entry = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert (entry["actor"], entry["commit_author"]) == ("alice", "Mallory")
    assert schema_check.problems(entry, schema_check.load("journal-entry")) == []


def test_adopt_as_someone_else_is_refused_and_adopts_nothing(signed, capsys):
    project, _ = signed
    manual_commit(project)
    assert main(["journal", "adopt", "HEAD", "--intent", "theirs", "--as", "ada"]) == 1
    assert "you sign only as yourself" in capsys.readouterr().err
    assert len(u.since_baseline(load(project))) == 1  # still unrecorded


def test_adopt_with_no_verified_identity_adopts_nothing(signed, capsys):
    project, who = signed
    manual_commit(project)
    who["now"] = None
    assert main(["journal", "adopt", "HEAD", "--intent", "offline"]) == 1
    assert "catalyst identity login" in capsys.readouterr().err
    assert len(u.since_baseline(load(project))) == 1


def test_adopt_prints_the_entry_it_wrote(proj, capsys):
    sha = manual_commit(proj)
    assert main(["journal", "adopt", sha[:10], "--intent", "hand-written greeting", "--json"]) == 0
    entry = json.loads(capsys.readouterr().out)
    assert entry["commit"] == sha and entry["origin"] == "manual"
    assert schema_check.problems(entry, schema_check.load("journal-entry")) == []


def test_adopt_keeps_an_unregistered_author_and_asks_a_fix_for_its_artifact(proj):
    """BUG-000017: an author who is no registered user is recorded as git
    gives them, as information; the signer is the actor (BUG-000044). A fix
    or feature adopted names its artifact, as on append."""
    write(proj / "src" / "other.py", "y = 2\n")
    git(proj, "add", "src/other.py")
    git(proj, "-c", "user.name=Grace Hopper", "-c", "user.email=g@h", "commit", "-qm", "outside edit")
    with pytest.raises(j.JournalError, match="serves an artifact"):
        u.adopt(load(proj), ["HEAD"], ["outside edit"], tier="fix")
    entries = u.adopt(load(proj), ["HEAD"], ["outside edit"], tier="fix", targets=[f"ITEM-000001-{USERID}"])
    assert (entries[0]["actor"], entries[0]["commit_author"]) == ("ada", "Grace Hopper")


def test_adopt_a_range_in_order_keeps_the_chain(proj):
    first = manual_commit(proj, text="one\n", msg="chore: one")
    manual_commit(proj, text="two\n", msg="chore: two")
    entries = u.adopt(load(proj), [f"{first}~1..HEAD"], ["hand edits"])
    assert len(entries) == 2 and entries[1]["files"][0]["before"] == entries[0]["files"][0]["after"]
    dep = load(proj)
    assert [i for i in j.verify(dep) if i.code == "chain"] == []
    with pytest.raises(j.JournalError, match="intent"):
        u.adopt(dep, ["HEAD"], [])


def test_commit_msg_hook_notes_a_change_made_by_hand_and_lets_it_through(proj, capsys):
    # a hand-made source change is onboarded by the source's monitor, never refused (fw-STRUCTURE-000035)
    write(proj / "src" / "hand.py", "x\n")
    git(proj, "add", "src/hand.py")
    msg = proj / "MSG"
    msg.write_text("chore: by hand\n", encoding="utf-8")
    assert main(["hook", "commit-msg", str(msg)]) == 0
    assert "Catalyst-Note: -1 onboards 1 file(s): +src/hand.py" in msg.read_text(encoding="utf-8")
    set_pointer(proj, strict_journal=True)
    assert main(["hook", "commit-msg", str(msg)]) == 0
    j.append(
        load(proj),
        j.AppendRequest(
            command="/status",
            action="create",
            artifact="x",
            targets=[],
            intent=["journaled"],
            files=["src/hand.py"],
            actor="ada",
        ),
    )
    assert main(["hook", "commit-msg", str(msg)]) == 0


def test_trace_reports_unrecorded_changes(proj, capsys):
    manual_commit(proj)
    assert main(["trace", "HEAD~1..HEAD"]) == 0  # a warning in the beta
    out = capsys.readouterr().out
    assert "WARNING unrecorded-change" in out and "1 with unrecorded changes" in out
    set_pointer(proj, strict_journal=True)
    assert main(["trace", "HEAD~1..HEAD"]) == 1
    assert "ERROR   unrecorded-change" in capsys.readouterr().out


def test_unrecorded_command_and_report(proj, capsys):
    sha = manual_commit(proj)
    assert main(["unrecorded", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert main(["unrecorded", "--strict"]) == 1  # the release gate fails whatever the format (BUG-000060)
    assert "(checked as errors)" in capsys.readouterr().out
    assert listed[0]["commit"] == sha and listed[0]["files"][0]["path"] == "src/app.py"
    assert schema_check.problems(listed, schema_check.load("unrecorded")) == []
    from catalyst.report import build, render

    r = build(load(proj))
    assert r["unrecorded_commits"] == 1 and r["adopted_commits"] == 0
    assert "1 unrecorded, 0 adopted" in render(r)
    set_pointer(proj, strict_journal=True)
    assert main(["unrecorded"]) == 1


def test_parse_raw_skips_the_working_copy_and_mode_only_changes():
    a, b = "a" * 40, "b" * 40
    tokens = [
        f":100644 100644 {a} {b} M",
        "src/x.py",
        f":160000 160000 {a} {b} M",
        ".criterion",
        f":100644 100644 {a} {b} M",
        ".criterion/rules/x.md",
        f":100644 100755 {a} {a} M",
        "run.sh",
        f":000000 100644 {'0' * 40} {b} A",
        "new.py",
    ]
    assert u._parse_raw(tokens) == [("src/x.py", a, b), ("new.py", None, b)]


def test_a_hand_commit_to_a_journaled_file_is_one_beta_warning_not_an_error(proj):
    journaled_commit(proj, "src/lib.py", "x = 1\n")
    manual_commit(proj, "src/lib.py", "x = 2\n", "chore: tweak by hand")
    report = check_run(load(proj))
    assert [e for e in report.errors if not e.startswith("structure:")] == []
    assert sum("unrecorded-change" in w and "src/lib.py" in w for w in report.warnings) == 1
    write(proj / "src" / "lib.py", "x = 3\n")  # edited again, not committed: work in progress
    assert any("unjournaled" in e for e in check_run(load(proj)).errors)


# --- regressions from the review (2026-09-28) -------------------------------
import datetime
import os


def at(epoch: int) -> str:
    return datetime.datetime.fromtimestamp(epoch, datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def commit_at(project, epoch, msg, *paths):
    git(project, "add", *(paths or ["-A"]))
    env = dict(os.environ, GIT_COMMITTER_DATE=f"@{epoch} +0000", GIT_AUTHOR_DATE=f"@{epoch} +0000")
    subprocess.run(["git", "-C", str(project), "commit", "-qm", msg], check=True, env=env, capture_output=True)
    return git(project, "rev-parse", "HEAD")


def journal_at(project, epoch, path):
    j.append(
        load(project),
        j.AppendRequest(
            command="/status",
            action="update",
            artifact="x",
            targets=[],
            intent=["agent work"],
            files=[path],
            actor="ada",
            timestamp=at(epoch),
        ),
    )


def journal_errors(project):
    return [i for i in j.verify(load(project)) if i.level == "error" and not i.legacy]


T = 2_000_000_000


def test_adopt_continues_the_chain_from_an_uncommitted_journaled_state(proj):
    write(proj / "f.txt", "A\n")
    journal_at(proj, T, "f.txt")  # journaled, never committed
    write(proj / "f.txt", "B\n")
    sha = commit_at(proj, T + 10, "chore: by hand", "f.txt")
    u.adopt(load(proj), [sha], ["hand edit"])
    assert journal_errors(proj) == [] and u.since_baseline(load(proj)) == []


def test_adopting_an_old_commit_after_newer_journal_work_is_history_only(proj):
    write(proj / "f.txt", "B\n")
    old = commit_at(proj, T, "chore: by hand", "f.txt")
    write(proj / "f.txt", "C\n")
    journal_at(proj, T + 10, "f.txt")
    commit_at(proj, T + 20, "chore: agent", "f.txt")
    entries = u.adopt(load(proj), [old], ["hand edit"])
    assert entries[0]["files"][0]["superseded"] is True
    assert journal_errors(proj) == [] and u.since_baseline(load(proj)) == []
    assert j.last_after(load(proj))["f.txt"] != entries[0]["files"][0]["after"]


@pytest.mark.parametrize("later", [["S2"], ["S2", "S3"]])
def test_adopting_an_old_commit_skipped_by_later_journal_work_is_history_only(proj, later):
    """Issue #427: a hand commit (S0 -> S1) whose result the chain never saw, adopted after a later state of the path
    was journaled (S0 -> S2, ...): it must not be appended as the newest state, which made the later commit look
    unrecorded and, with one more journaled commit, left the chain older than HEAD (`journal unjournaled`)."""
    write(proj / "f.txt", "S0\n")
    journal_at(proj, T, "f.txt")
    commit_at(proj, T + 1, "chore: s0", "f.txt")
    write(proj / "f.txt", "S1\n")
    old = commit_at(proj, T + 2, "chore: by hand", "f.txt")
    for i, text in enumerate(later):
        write(proj / "f.txt", f"{text}\n")
        journal_at(proj, T + 10 + 2 * i, "f.txt")
        commit_at(proj, T + 11 + 2 * i, f"chore: {text.lower()}", "f.txt")
    assert [c.sha for c in u.since_baseline(load(proj))] == [old]
    (entry,) = u.adopt(load(proj), [old], ["hand edit"])
    assert entry["files"][0]["superseded"] is True
    assert journal_errors(proj) == [] and u.since_baseline(load(proj)) == []
    assert j.last_after(load(proj))["f.txt"] == git(proj, "rev-parse", "HEAD:f.txt")
    assert not any("unjournaled" in e for e in check_run(load(proj)).errors)


def test_adopting_the_creation_of_a_file_whose_deletion_is_journaled_is_history_only(proj):
    """BUG-000045: a file made and then removed by hand, the removal adopted first: adopting the creation later must
    not put it in the chain, or the removal's entry would wait for it in the journal's causal order."""
    write(proj / "note.md", "a note\n")
    made = commit_at(proj, T, "chore: a note", "note.md")
    git(proj, "rm", "-q", "note.md")
    removed = commit_at(proj, T + 10, "chore: no note")
    u.adopt(load(proj), [removed], ["removed by hand"])
    (entry,) = u.adopt(load(proj), [made], ["made by hand"])
    assert entry["files"][0]["superseded"] is True
    assert journal_errors(proj) == [] and u.since_baseline(load(proj)) == []
    assert not [i for i in j.verify(load(proj)) if i.code == "time-order"]


def test_a_baseline_missing_from_the_clone_warns_instead_of_crashing(proj, capsys):
    set_pointer(proj, journal_since="1" * 40)
    dep = load(proj)
    assert u.baseline_missing(dep) and u.since_baseline(dep) == []
    assert any("not in this clone" in w for w in check_run(dep).warnings)
    assert main(["trace", "HEAD~1..HEAD"]) == 0
    assert "not in this clone" in capsys.readouterr().out
    assert main(["unrecorded"]) == 1


def test_a_hand_revert_to_an_older_journaled_state_is_detected_and_adoptable(proj):
    write(proj / "f.txt", "A\n")
    journal_at(proj, T, "f.txt")
    commit_at(proj, T + 1, "chore: a", "f.txt")
    write(proj / "f.txt", "B\n")
    journal_at(proj, T + 2, "f.txt")
    commit_at(proj, T + 3, "chore: b", "f.txt")
    write(proj / "f.txt", "A\n")
    revert = commit_at(proj, T + 4, "chore: back to a", "f.txt")
    assert [c.sha for c in u.since_baseline(load(proj))] == [revert]
    u.adopt(load(proj), [revert], ["reverted by hand"])
    assert journal_errors(proj) == [] and u.since_baseline(load(proj)) == []


def test_a_path_with_a_space_is_reported_once(proj):
    write(proj / "a b.txt", "1\n")
    journal_at(proj, T, "a b.txt")
    commit_at(proj, T + 1, "chore: a b", "a b.txt")
    write(proj / "a b.txt", "2\n")
    commit_at(proj, T + 2, "chore: by hand", "a b.txt")
    report = check_run(load(proj))
    assert not any("unjournaled" in e for e in report.errors)
    assert sum("a b.txt" in w for w in report.warnings) == 1


def test_a_project_in_a_subdirectory_of_its_repository(tmp_path, monkeypatch):
    from catalyst_fixtures import git_init

    mono = tmp_path / "mono"
    mono.mkdir()
    project = make_project(mono)  # mono/app, not a repository of its own
    git_init(project / ".criterion")
    subprocess.run(["git", "init", "-q", str(mono)], check=True)
    for k, v in (("user.name", "Ada Lovelace"), ("user.email", "ada@example.com")):
        git(mono, "config", k, v)
    write(mono / ".gitignore", "/app/.criterion\n")
    git(mono, "add", "-A")
    git(mono, "commit", "-qm", "init")
    monkeypatch.chdir(project)
    set_pointer(project, format="1.0-rc", journal_since=git(mono, "rev-parse", "HEAD"))
    journal_at(project, T, "app.catalyst")
    write(project / "src" / "a.py", "a\n")
    journal_at(project, T, "src/a.py")
    commit_at(mono, T + 1, "chore: work")
    assert u.since_baseline(load(project)) == []
    write(project / "src" / "a.py", "b\n")
    commit_at(mono, T + 2, "chore: by hand")
    assert [[p for p, _, _ in c.changes] for c in u.since_baseline(load(project))] == [["src/a.py"]]


def test_a_legacy_deployment_is_warned_about_and_read_only_at_a_release_format(tmp_path, capsys):
    """R3.4's deprecation window: a 0.x pointer or an in-project criterion is
    warned about; once the project declares a release format, writes refuse."""
    from catalyst.__main__ import main
    from catalyst.check import run as run_checks
    from catalyst_fixtures import USERID, make_project

    proj = make_project(tmp_path, git=True)
    warnings = run_checks(load(proj)).warnings
    assert any(w.startswith("legacy: this project uses the legacy pointer app.catalyst") for w in warnings)
    item = f"ITEM-000001-{USERID}"
    set_pointer(proj, format="1.0-rc")
    assert main(["--project", str(proj), "status", "set", item, "Done", "--as", "ada"]) == 0  # still written
    set_pointer(proj, format="1.0")
    capsys.readouterr()
    assert main(["--project", str(proj), "status", "set", item, "Open", "--as", "ada"]) == 1
    assert "read-only: this project uses the legacy pointer" in capsys.readouterr().err


def test_a_commit_carrying_a_commit_note_waits_for_the_monitor_and_is_never_a_format_error(proj, capsys):
    """BUG-000078: a hand commit whose message carries the hook's commit-note is onboarded by the source's monitor
    (fw-STRUCTURE-000035). check, trace and unrecorded name the monitor, not `journal adopt`, and only `--strict`
    fails on it; a commit without a note keeps the adopt advice and the format's level."""
    noted = manual_commit(proj, msg="chore: hand edit\n\nCatalyst-Note: -1 onboards 1 file(s): +src/app.py")
    set_pointer(proj, strict_journal=True)  # the format's level is error
    waits = "waits for the source's monitor (`catalyst monitor`)"

    report = check_run(load(proj))
    assert any("unrecorded-change" in w and waits in w for w in report.warnings)
    assert not any("unrecorded-change" in e for e in report.errors)

    assert main(["trace", "HEAD~1..HEAD"]) == 0
    out = capsys.readouterr().out
    assert f"WARNING unrecorded-change: {noted[:10]}" in out and waits in out and "journal adopt" not in out

    assert main(["unrecorded"]) == 0
    out = capsys.readouterr().out
    assert waits in out and "1 waiting for the source's monitor" in out
    assert main(["unrecorded", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed[0]["commit"] == noted and listed[0]["waits_for_monitor"] is True
    assert schema_check.problems(listed, schema_check.load("unrecorded")) == []
    assert main(["unrecorded", "--strict"]) == 1  # the release gate still wants it onboarded
    capsys.readouterr()

    plain = manual_commit(proj, path="src/other.py", msg="Hand edit ITEM-000001")
    report = check_run(load(proj))
    errors = [e for e in report.errors if "unrecorded-change" in e]
    assert len(errors) == 1 and plain[:10] in errors[0] and f"catalyst journal adopt {plain[:10]}" in errors[0]
    assert main(["unrecorded", "--json"]) == 1
    flags = {c["commit"]: c["waits_for_monitor"] for c in json.loads(capsys.readouterr().out)}
    assert flags == {noted: True, plain: False}
