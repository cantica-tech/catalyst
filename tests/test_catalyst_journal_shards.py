"""The journal's shards, its lock and content-based recording (roadmap R3.3):
one file per actor, machine and month; appends serialised; order and
"recorded" decided by content, never by clocks."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import replace as dataclass_replace

import pytest

from catalyst import journal as j, unrecorded as u
from catalyst.check import run as check_run
from catalyst.deployment import load
from catalyst_fixtures import make_project, write
from test_catalyst_journal import req


def git(repo, *args, env=None) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, encoding="utf-8", env=env
    ).stdout.strip()


@pytest.fixture
def project(tmp_path, monkeypatch):
    project = make_project(tmp_path, git=True)
    monkeypatch.chdir(project)
    return project


def test_an_append_goes_to_its_actors_shard_and_never_to_the_legacy_file(project):
    dep = load(project)
    write(project / "src" / "a.py", "a\n")
    entry = j.append(dep, req(["src/a.py"], action="create", actor="Ada Lovelace"))
    machine = j.machine()
    shard = dep.root / "development" / "journal" / f"ada-lovelace@{machine}" / f"{entry['timestamp'][:7]}.jsonl"
    assert json.loads(shard.read_text(encoding="utf-8")) == entry
    assert (dep.root / j.LEGACY).read_text(encoding="utf-8") == ""  # the fixture's pre-0.50 file, untouched
    assert j.machine() == machine and len(machine) == 6  # created once
    assert [dep.root / rel for rel in j.sources(dep)] == [dep.root / j.LEGACY, shard]
    assert [e for _, e, _ in j.read(dep)] == [entry]
    assert j.read(dep)[0][0] == f"journal/ada-lovelace@{machine}/{entry['timestamp'][:7]}.jsonl:1"


def test_shards_merge_in_causal_order_whatever_the_clocks_say(project):
    """Bob's clock is an hour behind: his edit, made after Ada's, carries an
    earlier timestamp. The chain, not the clock, decides the order."""
    dep = load(project)
    write(project / "src" / "f.py", "ada\n")
    j.append(dep, req(["src/f.py"], action="create", actor="ada", timestamp="2026-10-09T12:00:00Z"))
    write(project / "src" / "f.py", "bob\n")
    j.append(dep, req(["src/f.py"], actor="bob", timestamp="2026-10-09T11:00:00Z"))
    assert [(e or {}).get("actor") for _, e, _ in j.read(dep)] == ["ada", "bob"]
    assert [i for i in j.verify(dep) if i.code in ("chain", "unjournaled")] == []
    assert j.last_after(dep)["src/f.py"] == j.git(project, "hash-object", "src/f.py")


def test_an_entry_that_depends_on_nothing_keeps_its_place_in_time(project):
    """A second actor's first entry only creates files: it is ready at once, but must not overtake an earlier entry
    that waits on its own shard's chain (an old journal out of causal order). Before the fix it jumped to the front,
    and every later entry was reported out of time order."""
    dep = load(project)

    def entry(actor: str, ts: str, path: str, before, after) -> str:
        files = [{"path": path, "before": before, "after": after}]
        return json.dumps(
            {
                "timestamp": ts,
                "actor": actor,
                "command": "x",
                "action": "update",
                "artifact": "a",
                "targets": [],
                "intent": ["i"],
                "files": files,
            }
        )

    shards = dep.root / "development" / "journal"
    write(
        shards / "ada@m1" / "2026-10.jsonl",
        entry("ada", "2026-10-01T10:00:00Z", "src/x.py", "h2", "h3")
        + "\n"  # waits for h2, which comes next
        + entry("ada", "2026-10-01T11:00:00Z", "src/x.py", None, "h2")
        + "\n",
    )
    write(shards / "bob@m2" / "2026-10.jsonl", entry("bob", "2026-10-02T09:00:00Z", "src/y.py", None, "y1") + "\n")
    order = [((e or {}).get("actor"), (e or {}).get("timestamp")[11:13]) for _, e, _ in j.read(dep)]
    assert order == [("ada", "10"), ("ada", "11"), ("bob", "09")]


def _of_one_file(project, rows: dict[str, list[tuple]]) -> list[tuple]:
    """Write each actor's changes of one file, `(second, before, after)`, and return `(actor, after)` as they read."""
    dep = load(project)
    for actor, changes in rows.items():
        lines = [
            json.dumps(
                {
                    "timestamp": f"2026-10-01T10:00:{second:02}Z",
                    "actor": actor,
                    "command": "x",
                    "action": "update",
                    "artifact": "a",
                    "targets": [],
                    "intent": ["i"],
                    "files": [{"path": "src/m.md", "before": before, "after": after}],
                }
            )
            for second, before, after in changes
        ]
        write(dep.root / "development" / "journal" / f"{actor}@m1" / "2026-10.jsonl", "\n".join(lines) + "\n")
    return [((e or {}).get("actor"), (e or {})["files"][0]["after"]) for _, e, _ in j.read(dep)]


@pytest.mark.parametrize("bobs", [5, 6], ids=["the same second", "a clock a second ahead"])
def test_a_merge_is_read_after_the_edit_it_took_in(project, bobs):
    """Ada and Bob change one version, and Ada's merge starts from Bob's (BUG seen on a fast Linux machine). None of the
    entries left is ready: the merge waits for Bob's edit, which waits for a version Ada's edit replaced."""
    rows = {"ada": [(4, None, "v1"), (5, "v1", "ada"), (5, "bob", "bob")], "bob": [(bobs, "v1", "bob")]}
    assert _of_one_file(project, rows) == [("ada", "v1"), ("ada", "ada"), ("bob", "bob"), ("ada", "bob")]
    assert [i for i in j.verify(load(project)) if i.code == "chain"] == []


def test_entries_that_wait_for_each_other_are_read_in_time(project):
    """Bob later restores the very content Ada's entry started from: that did not cause it, so he does not go first."""
    rows = {"ada": [(1, None, "v1"), (2, "old", "new")], "bob": [(9, "new", "old")]}
    assert _of_one_file(project, rows) == [("ada", "v1"), ("ada", "new"), ("bob", "old")]


def test_an_entry_that_changes_a_file_twice_waits_on_nothing_of_its_own(project):
    """`catalyst init` writes a file, then rewrites it, in one entry: its second change starts from its first. It
    must not wait on itself, nor be overtaken by a later entry that happens to restore the same content."""
    dep = load(project)

    def entry(actor: str, ts: str, files: list) -> str:
        return json.dumps(
            {
                "timestamp": ts,
                "actor": actor,
                "command": "x",
                "action": "update",
                "artifact": "a",
                "targets": [],
                "intent": ["i"],
                "files": [{"path": p, "before": b, "after": a} for p, b, a in files],
            }
        )

    shards = dep.root / "development" / "journal"
    write(
        shards / "ada@m1" / "2026-10.jsonl",
        entry("ada", "2026-10-01T10:00:00Z", [("src/c.md", None, "c1"), ("src/c.md", "c1", "c2")]) + "\n",
    )
    write(
        shards / "bob@m2" / "2026-10.jsonl",
        entry("bob", "2026-10-02T09:00:00Z", [("src/n.md", None, "n1")])
        + "\n"
        + entry("bob", "2026-10-02T10:00:00Z", [("src/c.md", "c2", "c1")])
        + "\n",
    )
    order = [((e or {}).get("actor"), (e or {}).get("timestamp")[5:13]) for _, e, _ in j.read(dep)]
    assert order == [("ada", "10-01T10"), ("bob", "10-02T09"), ("bob", "10-02T10")]


def test_an_entry_that_records_a_file_unchanged_waits_on_nothing_of_its_own(project):
    """An entry that records a file it found in place (its before is its after) produces that state itself: it does
    not wait for it, nor let another source that later produces the same content overtake it."""
    dep = load(project)

    def entry(actor: str, ts: str, files: list) -> str:
        return json.dumps(
            {
                "timestamp": ts,
                "actor": actor,
                "command": "x",
                "action": "update",
                "artifact": "a",
                "targets": [],
                "intent": ["i"],
                "files": [{"path": p, "before": b, "after": a} for p, b, a in files],
            }
        )

    shards = dep.root / "development" / "journal"
    write(
        shards / "ada@m1" / "2026-10.jsonl",
        entry("ada", "2026-10-01T10:00:00Z", [("src/u.md", "u1", "u1"), ("src/n.md", None, "n1")]) + "\n",
    )
    write(
        shards / "bob@m2" / "2026-10.jsonl",
        entry("bob", "2026-10-02T09:00:00Z", [("src/b.md", None, "b1")])
        + "\n"
        + entry("bob", "2026-10-02T10:00:00Z", [("src/u.md", "u1", "u2")])
        + "\n"
        + entry("bob", "2026-10-02T11:00:00Z", [("src/u.md", "u2", "u1")])
        + "\n",
    )
    order = [((e or {}).get("actor"), (e or {}).get("timestamp")[5:13]) for _, e, _ in j.read(dep)]
    assert order == [("ada", "10-01T10"), ("bob", "10-02T09"), ("bob", "10-02T10"), ("bob", "10-02T11")]


def test_concurrent_appends_are_serialised(project):
    """Eight processes journal at once: every entry lands whole, the chain of
    the file they all name stays intact."""
    write(project / "shared.txt", "same\n")
    for i in range(8):
        write(project / f"f{i}.txt", f"{i}\n")
    code = (
        "import sys\n"
        "from catalyst import journal as j\n"
        "from catalyst.deployment import load\n"
        "i = sys.argv[1]\n"
        "j.append(load('.'), j.AppendRequest(command='/x', action='create', artifact='x', targets=[],"
        " intent=['parallel'], files=[f'f{i}.txt', 'shared.txt'], actor=f'agent{i}', allow_unchanged=True))\n"
    )
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path))
    procs = [subprocess.Popen([sys.executable, "-c", code, str(i)], cwd=project, env=env) for i in range(8)]
    assert [p.wait(timeout=120) for p in procs] == [0] * 8
    dep = load(project)
    rows = [e for _, e, _ in j.read(dep) if e is not None]
    assert len(rows) == len(j.read(dep)) == 8
    shared = [f for e in rows for f in e["files"] if f["path"] == "shared.txt"]
    assert shared[0]["before"] is None and all(f["before"] == shared[0]["after"] for f in shared[1:])
    assert [i for i in j.verify(dep) if i.level == "error"] == []


def test_an_entry_is_stamped_when_written_not_when_requested(project, monkeypatch):
    """BUG-000061: a request built first but written second (it waited for the lock) is stamped after the one that
    overtook it, so the journal reads back in the order it was written. Stamped when built, the overtaken entry
    (a file's later, unchanged state) came first, before the entry that created the file."""
    write(project / "shared.txt", "same\n")
    clock = iter(f"2026-10-02T10:00:0{n}Z" for n in range(10))
    monkeypatch.setattr(j, "now", lambda: next(clock))
    late = j.AppendRequest(
        command="/x", action="update", artifact="x", targets=[], intent=["second"], files=["shared.txt"], actor="bob"
    )
    first = j.AppendRequest(
        command="/x", action="create", artifact="x", targets=[], intent=["first"], files=["shared.txt"], actor="ada"
    )
    dep = load(project)
    j.append(dep, first)
    j.append(dep, dataclass_replace(late, allow_unchanged=True))
    rows = [e for _, e, _ in j.read(load(project)) if e]
    assert [e["actor"] for e in rows] == ["ada", "bob"]
    assert rows[0]["timestamp"] < rows[1]["timestamp"]
    assert rows[0]["files"][0]["before"] is None


def test_an_append_waits_for_the_journal_lock(project):
    """The append starts once the lock is held: taking it runs git first, which can be slow on a busy machine."""
    dep = load(project)
    write(project / "src" / "a.py", "a\n")
    taken, released = threading.Event(), threading.Event()

    def hold():
        with j.journal_lock(dep):
            taken.set()
            time.sleep(0.3)
            released.set()

    holder = threading.Thread(target=hold)
    holder.start()
    assert taken.wait(30)
    j.append(dep, req(["src/a.py"], action="create"))
    assert released.is_set()
    holder.join()


def test_a_commit_made_before_it_is_journaled_is_recorded(tmp_path, monkeypatch):
    """Committing first and journaling second, or a committer clock far
    ahead, changes nothing: the commit's result is in the journal."""
    from test_catalyst_unrecorded import fresh_project

    project = fresh_project(tmp_path, monkeypatch)
    write(project / "src" / "late.py", "x = 1\n")
    git(project, "add", "src/late.py")
    future = dict(os.environ, GIT_COMMITTER_DATE="@4000000000 +0000", GIT_AUTHOR_DATE="@4000000000 +0000")
    git(project, "commit", "-qm", "chore: committed first", env=future)
    assert [c.subject for c in u.since_baseline(load(project))] == ["chore: committed first"]
    j.append(load(project), req(["src/late.py"], action="create", allow_unchanged=True))  # already committed
    assert u.since_baseline(load(project)) == []
    assert not [e for e in check_run(load(project)).errors if "unrecorded" in e]


def test_ids_and_the_structure_check_read_every_shard(project):
    from catalyst.corpus import load_corpus
    from catalyst.ids import highest_number
    from check_deployment import check_journal_exists

    dep = load(project)
    write(project / "src" / "a.py", "a\n")
    j.append(dep, req(["src/a.py"], action="create", artifact="ITEM-000042-AbCd1234"))
    assert highest_number(dep, load_corpus(dep), "ITEM") == 42
    assert check_journal_exists(dep.root) == []
    shard = dep.root / j.sources(dep)[-1]
    shard.write_text(shard.read_text(encoding="utf-8") + "{not json\n", encoding="utf-8")
    name = shard.relative_to(dep.root / "development").as_posix()
    assert any(f"{name}:2 is not valid JSON" in e for e in check_journal_exists(dep.root))


def test_files_committed_as_journaled_are_found_in_one_batch_in_a_monorepo(tmp_path, monkeypatch):
    """check's `_matching_head` asks git once per repository, and finds HEAD's
    blobs for a project below the repository's top level."""
    from catalyst.check import _matching_head

    mono = tmp_path / "mono"
    project = make_project(mono)  # mono/app, its .criterion inside
    git(mono, "init", "-q")
    write(project / "src" / "same.py", "same\n")
    write(project / "src" / "edited.py", "v1\n")
    git(mono, "add", "-A")
    git(mono, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    write(project / "src" / "edited.py", "v2\n")
    dep = load(project)
    assert _matching_head(dep, {"src/same.py", "src/edited.py", "src/gone.py"}) == {"src/same.py"}
