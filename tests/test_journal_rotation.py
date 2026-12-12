"""Journal and log rotation by time or size, zipped, and the machine settings that drive it (fw-STRUCTURE-000040,
REQ-000140).

`CATALYST_HOME` is a fresh directory per test (conftest), whose settings pin the journal to monthly shards; each
test here writes the rotation it tests.
"""

from __future__ import annotations

import json
import zipfile
from datetime import UTC, datetime, timedelta

import pytest

from catalyst import command_log, criterion, journal as j, rotation, settings
from catalyst.__main__ import main
from catalyst.deployment import load
from catalyst_fixtures import make_project, write
from check_deployment import check_journal_exists
from test_catalyst_journal import req


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A git-backed deployment on a kernel that reads zipped shards, run from its root."""
    project = make_project(tmp_path, git=True)
    monkeypatch.chdir(project)
    monkeypatch.setattr(j, "archives_allowed", lambda dep: True)
    return project


def _shards(dep, actor: str) -> list[str]:
    """The names in an actor's shard folder on this machine."""
    folder = dep.root / j.SHARDS / f"{actor}@{j.machine()}"
    return sorted(p.name for p in folder.iterdir())


# --- settings ------------------------------------------------------------------------------


def test_settings_default_set_reset_and_refuse(capsys):
    """Unset keys read as their defaults; `set` stores a valid value, `reset` removes it; a bad value is refused."""
    settings.path().unlink()
    assert settings.load() == settings.DEFAULTS
    assert settings.DEFAULTS["rotation"]["logs"] == {"period": "daily", "max_mib": 10, "keep": 30}
    assert main(["settings", "set", "rotation.logs.period", "Weekly"]) == 0
    assert settings.get("rotation.logs.period") == "weekly"
    assert main(["settings", "set", "rotation.logs.keep", "-1"]) == 2
    assert main(["settings", "set", "rotation.journal.period", "hourly"]) == 2
    with pytest.raises(SystemExit):
        main(["settings", "set", "rotation.nope", "1"])
    capsys.readouterr()
    assert main(["settings", "show", "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["settings"]["rotation"]["logs"]["period"] == "weekly"
    assert shown["defaults"] == settings.DEFAULTS and shown["path"] == str(settings.path())
    assert main(["settings", "reset", "rotation.logs.period"]) == 0
    assert settings.get("rotation.logs.period") == "daily"


def test_a_malformed_settings_file_reads_as_defaults():
    """A file catalyst cannot parse, or a value it does not accept, never stops a command: the default applies."""
    settings.path().write_text('[rotation.logs]\nperiod = "fortnightly"\nmax_mib = 3\n', encoding="utf-8")
    assert settings.get("rotation.logs.period") == "daily" and settings.get("rotation.logs.max_mib") == 3
    settings.path().write_text("not [ toml", encoding="utf-8")
    assert settings.load() == settings.DEFAULTS


def test_period_keys():
    """Daily, ISO-weekly, monthly, or none."""
    when = datetime(2026, 12, 31, 23, 0, tzinfo=UTC)
    assert rotation.period_key(when, "daily") == "2026-12-31"
    assert rotation.period_key(when, "weekly") == "2026-W53"
    assert rotation.period_key(when, "monthly") == "2026-12"
    assert rotation.period_key(when, "none") == ""


# --- command logs ----------------------------------------------------------------------------


def test_a_log_from_an_earlier_day_is_zipped_and_a_new_one_begins():
    """Daily rotation: yesterday's log becomes `commands-<its first start>.log.zip`, holding it byte for byte."""
    settings.set_value("rotation.logs.period", "daily")
    yesterday = datetime.now(UTC) - timedelta(days=1)
    command_log.record(["check"], yesterday, 0)
    path = command_log.log_path("catalyst-core")
    old = path.read_bytes()
    command_log.record(["list"], datetime.now(UTC), 0)
    (archive,) = sorted(path.parent.glob(command_log.ARCHIVE_GLOB))
    assert archive.name == f"commands-{yesterday.strftime('%Y%m%dT%H%M%SZ')}.log.zip"
    with zipfile.ZipFile(archive) as zf:
        assert zf.namelist() == ["commands.log"] and zf.read("commands.log") == old
    assert [json.loads(x)["command"] for x in path.read_text(encoding="utf-8").splitlines()] == ["list"]


def test_a_log_at_its_size_is_zipped_and_only_keep_archives_stay(monkeypatch):
    """Size rotation with `keep`: past the limit the log is zipped; the oldest archives beyond `keep` are removed."""
    settings.set_value("rotation.logs.period", "none")
    settings.set_value("rotation.logs.keep", 2)
    monkeypatch.setattr(rotation, "MIB", 300)  # max_mib 1 = 300 bytes: one or two lines
    settings.set_value("rotation.logs.max_mib", 1)
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for n in range(10):
        command_log.record(["check"], start + timedelta(seconds=n), 0)
    folder = command_log.log_path("catalyst-core").parent
    archives = sorted(folder.glob(command_log.ARCHIVE_GLOB))
    assert len(archives) == 2
    assert not list(folder.glob("*.rotating.*"))


def test_keep_zero_keeps_every_archive(monkeypatch):
    """`keep = 0` never removes an archive."""
    settings.set_value("rotation.logs.period", "none")
    settings.set_value("rotation.logs.keep", 0)
    monkeypatch.setattr(rotation, "MIB", 200)
    settings.set_value("rotation.logs.max_mib", 1)
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for n in range(8):
        command_log.record(["check"], start + timedelta(seconds=n), 0)
    assert len(list(command_log.log_path("catalyst-core").parent.glob(command_log.ARCHIVE_GLOB))) >= 4


# --- the journal -------------------------------------------------------------------------------


def test_daily_shards_zip_the_day_before_and_the_journal_reads_whole(project):
    """A new day's append opens its own shard and zips the earlier one; every read sees both, in order."""
    settings.set_value("rotation.journal.period", "daily")
    dep = load(project)
    write(project / "src" / "a.py", "1\n")
    first = j.append(dep, req(["src/a.py"], action="create", actor="ada", timestamp="2026-12-10T09:00:00Z"))
    shard = dep.root / j.SHARDS / f"ada@{j.machine()}" / "2026-12-10.jsonl"
    before = shard.read_bytes()
    write(project / "src" / "a.py", "2\n")
    second = j.append(dep, req(["src/a.py"], actor="ada", timestamp="2026-12-11T09:00:00Z"))
    assert _shards(dep, "ada") == ["2026-12-10.jsonl.zip", "2026-12-11.jsonl"]
    with zipfile.ZipFile(str(shard) + ".zip") as zf:
        assert zf.read("2026-12-10.jsonl") == before  # byte for byte
    assert [e for _, e, _ in j.read(dep)] == [first, second]
    assert j.read(dep)[0][0].endswith("2026-12-10.jsonl.zip:1")
    assert [i for i in j.verify(dep) if i.level == "error"] == []
    assert check_journal_exists(dep.root) == []
    assert j.unjournaled(dep) == []


def test_a_shard_at_its_size_continues_in_the_next_part(project, monkeypatch):
    """Past `max_mib`, the same period continues in `<period>.002.jsonl`, and the full part is zipped."""
    settings.set_value("rotation.journal.period", "monthly")
    settings.set_value("rotation.journal.max_mib", 1)
    monkeypatch.setattr(rotation, "MIB", 50)  # every entry is bigger than this
    dep = load(project)
    entries = []
    for n in range(3):
        write(project / "src" / "a.py", f"{n}\n")
        entries.append(
            j.append(
                dep,
                req(
                    ["src/a.py"],
                    action="create" if n == 0 else "update",
                    actor="ada",
                    timestamp=f"2026-12-1{n}T09:00:00Z",
                ),
            )
        )
    assert _shards(dep, "ada") == ["2026-12.002.jsonl.zip", "2026-12.003.jsonl", "2026-12.jsonl.zip"]
    assert [e for _, e, _ in j.read(dep)] == entries


def test_an_archive_beside_its_shard_is_read_once(project):
    """A rotation stopped after writing the zip but before removing the shard: the shard is read, the zip skipped."""
    dep = load(project)
    write(project / "src" / "a.py", "1\n")
    entry = j.append(dep, req(["src/a.py"], action="create", actor="ada"))
    (rel,) = [r for r in j.sources(dep) if f"/ada@{j.machine()}/" in r]
    rotation.zip_file(dep.root / rel, dep.root / (rel + ".zip"))
    assert [e for _, e, _ in j.read(dep)] == [entry]
    assert check_journal_exists(dep.root) == []


def test_a_broken_archive_is_an_inv17_error(project):
    """A zipped shard check cannot read is reported, never skipped."""
    dep = load(project)
    folder = dep.root / j.SHARDS / "ada@abcdef"
    folder.mkdir(parents=True)
    (folder / "2026-12-01.jsonl.zip").write_bytes(b"not a zip")
    assert any("not a readable zipped journal shard" in e for e in check_journal_exists(dep.root))


def test_a_deployment_on_an_older_kernel_is_never_archived(tmp_path, monkeypatch):
    """A kernel before 0.136.0 cannot read archives: its shards rotate by name but are never zipped, so an older
    catalyst reading the criterion misses nothing (the mixed-runtime case)."""
    project = make_project(tmp_path, git=True)
    monkeypatch.chdir(project)
    settings.set_value("rotation.journal.period", "daily")
    dep = load(project)
    dep.pointer["kernel_version"] = "0.135.2"
    assert not j.archives_allowed(dep)
    dep.pointer["kernel_version"] = "0.136.0"
    assert j.archives_allowed(dep)
    dep.pointer["kernel_version"] = "0.135.2"
    write(project / "src" / "a.py", "1\n")
    j.append(dep, req(["src/a.py"], action="create", actor="ada", timestamp="2026-12-10T09:00:00Z"))
    write(project / "src" / "a.py", "2\n")
    j.append(dep, req(["src/a.py"], actor="ada", timestamp="2026-12-11T09:00:00Z"))
    assert _shards(dep, "ada") == ["2026-12-10.jsonl", "2026-12-11.jsonl"]


def test_a_shard_reopened_beside_its_archive_hides_no_line(project):
    """An older writer opened the shard again after it was zipped: both are read, and none of their lines is lost."""
    settings.set_value("rotation.journal.period", "monthly")
    dep = load(project)
    write(project / "src" / "a.py", "1\n")
    first = j.append(dep, req(["src/a.py"], action="create", actor="ada", timestamp="2026-12-10T09:00:00Z"))
    shard = dep.root / j.SHARDS / f"ada@{j.machine()}" / "2026-12.jsonl"
    rotation.zip_file(shard, shard.with_name(shard.name + ".zip"))
    shard.unlink()
    write(project / "src" / "a.py", "2\n")
    second = j.append(dep, req(["src/a.py"], actor="ada", timestamp="2026-12-11T09:00:00Z"))
    assert _shards(dep, "ada") == ["2026-12.002.jsonl", "2026-12.jsonl.zip"]  # catalyst never reopens an archive
    newer = shard.with_name("2026-12.002.jsonl")
    newer.replace(shard)  # as an older kernel, which knows no archive, would have written it
    assert _shards(dep, "ada") == ["2026-12.jsonl", "2026-12.jsonl.zip"]
    assert [e for _, e, _ in j.read(dep)] == [first, second]
    assert check_journal_exists(dep.root) == []


def test_a_shared_criterion_is_archived_only_once_its_shared_branch_reads_archives(tmp_path, monkeypatch):
    """The base branch's catalyst checks every pull request: a closed shard stays plain until that branch, as last
    fetched, is on 0.136.0, and the next append then zips it. Unknown (never fetched) counts as not yet."""
    project = make_project(tmp_path, git=True)
    monkeypatch.chdir(project)
    settings.set_value("rotation.journal.period", "daily")
    dep = load(project)
    dep.pointer["kernel_version"] = "0.136.0"
    if not (dep.root / ".git").exists():
        j.git(dep.root, "init", "-q")
    j.git(dep.root, "remote", "add", "origin", "https://example.invalid/criterion.git")

    def append(n: int) -> None:
        write(project / "src" / "a.py", f"{n}\n")
        action = "create" if n == 10 else "update"
        j.append(dep, req(["src/a.py"], action=action, actor="ada", timestamp=f"2026-12-{n}T09:00:00Z"))

    def shared_branch_at(version: str) -> None:
        blob = j.git(dep.root, "hash-object", "-w", "--stdin", input=version + "\n")
        tree = j.git(dep.root, "mktree", input=f"100644 blob {blob}\tversion.txt\n")
        who = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        commit = j.git(dep.root, *who, "commit-tree", tree, "-m", version)
        j.git(dep.root, "update-ref", f"refs/remotes/origin/{criterion.shared_branch(dep)}", commit)

    append(10)
    append(11)
    assert _shards(dep, "ada") == ["2026-12-10.jsonl", "2026-12-11.jsonl"]  # never fetched
    shared_branch_at("0.135.2")
    append(12)
    assert _shards(dep, "ada") == ["2026-12-10.jsonl", "2026-12-11.jsonl", "2026-12-12.jsonl"]
    shared_branch_at("0.136.0")
    append(13)
    assert _shards(dep, "ada") == [
        "2026-12-10.jsonl.zip",
        "2026-12-11.jsonl.zip",
        "2026-12-12.jsonl.zip",
        "2026-12-13.jsonl",
    ]
    assert len([e for _, e, _ in j.read(dep) if e and e["actor"] == "ada"]) == 4


def test_a_criterion_on_a_server_is_not_archived(tmp_path):
    """A `catalyst serve` server's version is not known here: its criterion's closed shards stay plain."""
    dep = load(make_project(tmp_path, git=True))
    dep.pointer["kernel_version"] = "0.136.0"
    assert j.archives_allowed(dep)
    dep.pointer["share"] = "serve"
    assert not j.archives_allowed(dep)
