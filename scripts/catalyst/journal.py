"""The journal (Rules-of-Rules.md §12, INV-17): append, verify, restore, pin.

It is sharded: each actor on each machine appends to its own file,
`development/journal/<actor>@<machine>/<period>.jsonl` (the machine is a
random id kept in `$CATALYST_HOME/machine`), so two people — or one person
on two machines — never append to the same file and a shared criterion
merges without conflicts.

Shards rotate by time or size (fw-STRUCTURE-000040), as this machine's
`[rotation.journal]` settings say (`settings`): the period names the shard
(`2026-12-12` daily, `2026-W50` weekly, `2026-12` monthly, `journal` for
none), and a shard past `max_mib` is continued in the next part of the
same period (`2026-12-12.002.jsonl`). Once an append opens a new shard,
this actor's earlier shards on this machine are zipped beside themselves
(`<shard>.jsonl.zip`, the shard byte for byte) and read like any other: a
rotation never loses, changes or reorders an entry, and an archive is
never deleted (INV-17). A deployment made before kernel 0.50 also keeps
`development/journal.jsonl`, read as one more source and never written.
The journal reads as every source merged by timestamp, each source keeping
its own order. Appends run under the criterion's journal lock (`lock.py`),
so concurrent sessions never compute a `before` from a stale state. Every
read, append and lock goes through the criterion's store (`store.py`).

Paths are relative to the project root; working-copy files start with
`.criterion/` and are hashed into the working copy's own git repository,
every other path into the project's. Legacy entries (bare working-copy
paths, `<repo>:path` prefixes, absolute paths) are normalised on read.

Every blob a CLI-written entry references is pinned under
`refs/catalyst/journal` in its repository — a commit chain whose tree holds
each blob under its own hash — so `git gc` can never prune it and
point-in-time restore keeps working.

This writes into the repositories' own `.git` — the product's included:
`journal append` (and `init`, which journals the install) stores each
product file's blob (`git hash-object -w`) and creates or moves
`refs/catalyst/journal` there. The ref is local: it is pushed to `origin`
only by `catalyst journal pin --share`. Creating it is announced once per
repository on stderr; `git update-ref -d refs/catalyst/journal` removes it
(blobs it no longer reaches are then left to `git gc`, which breaks
point-in-time restore of those states).
"""

from __future__ import annotations

import collections
import contextlib
import datetime
import json
import os
import re
import secrets
import string
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

import project_file
from catalyst import __version__, proc
from catalyst.deployment import Deployment
from catalyst.store import store_for

LEGACY = "development/journal.jsonl"  # before kernel 0.50: read, never written
SHARDS = "development/journal"
ARCHIVE = ".zip"  # a closed shard, zipped: `<shard>.jsonl.zip` (fw-STRUCTURE-000040)
LOCK_STALE = 300.0  # an append hashes and pins every file it names
PIN_REF = "refs/catalyst/journal"
WC = ".criterion/"
ACTIONS = ("create", "update", "close", "retire", "status-change", "sync", "redact", "signal", "settle")
# Files operating systems drop into any directory and rewrite at will: never
# product work, so never unrecorded, and never unjournaled even when a journal
# entry once recorded one by mistake (RM-000044-yCNjAMXO).
NOISE = frozenset({".DS_Store", "Thumbs.db", "desktop.ini"})

REQUIRED = ("timestamp", "actor", "command", "action", "artifact", "targets", "intent", "files")
VIA = ("agent", "person", "server")  # how an entry's change was made (fw-STRUCTURE-000022, design 33 §3)
VIA_VARIABLE = "CATALYST_VIA"  # says it outright: `catalyst mcp` and `agent run` set it for what they run
AGENT_VARIABLES = ("AI_AGENT", "CLAUDECODE", "GEMINI_CLI")  # set by an agent for the commands its session runs


class JournalError(Exception):
    pass


def git(repo: Path, *args: str, input: str | None = None, check: bool = True) -> str:
    res = proc.run(["git", "-C", str(repo), *args], input=input)
    if check and res.returncode != 0:
        raise JournalError(f"git {' '.join(args)} failed in {repo}: {res.stderr.strip()}")
    return res.stdout.strip() if res.returncode == 0 else ""


def revisions(revs: list[str]) -> list[str]:
    """User-supplied git revisions/ranges, refused when one could be read as
    an option (`--output=F` makes `git log` write a file): every revision a
    user names reaches git through here."""
    for rev in revs:
        if not rev or rev.startswith("-") or "\0" in rev:
            raise ValueError(f"'{rev}' is not a revision or range")
    return list(revs)


def object_id(sha: str) -> bool:
    """A full hexadecimal git object id (what the journal records)."""
    return isinstance(sha, str) and len(sha) in (40, 64) and all(c in "0123456789abcdef" for c in sha)


def now() -> str:
    return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(value: str) -> datetime.datetime:
    """An ISO 8601 timestamp as an aware UTC datetime (JournalError if not)."""
    try:
        t = datetime.datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        raise JournalError(f"'{value}' is not an ISO 8601 timestamp") from None
    if t.tzinfo is None:
        t = t.replace(tzinfo=datetime.UTC)
    return t.astimezone(datetime.UTC)


def _entry_time(entry: dict) -> datetime.datetime | None:
    try:
        return parse_time(entry.get("timestamp", ""))
    except JournalError:
        return None


# --- paths ---------------------------------------------------------------
def canonical(dep: Deployment, path: str) -> str:
    """A journal path for a user-supplied path (absolute, or relative to the
    current directory)."""
    p = Path(path)
    absolute = p if p.is_absolute() else Path(os.getcwd()) / p
    absolute = Path(os.path.normpath(absolute))
    for base, prefix in (
        (dep.root, WC),
        (dep.root.resolve(), WC),
        (dep.project_root, ""),
        (dep.project_root.resolve(), ""),
    ):
        try:
            rel = absolute.relative_to(base)
        except ValueError:
            continue
        rel_s = rel.as_posix()
        if prefix == "" and rel_s.startswith(WC.rstrip("/")):
            return rel_s  # already through the .criterion symlink
        return prefix + rel_s
    real = Path(os.path.realpath(absolute))
    for base, prefix in ((dep.root.resolve(), WC), (dep.project_root.resolve(), "")):
        try:
            return prefix + real.relative_to(base).as_posix()
        except ValueError:
            continue
    raise JournalError(f"{path} is outside the project and its working copy")


def _project_names(dep: Deployment) -> set[str]:
    """The names a journal path's `<repo>:` prefix may give the project: its
    folder's, and the name `catalyst.toml` records, which a move keeps."""
    names = {dep.project_root.name}
    for key in ("project_name", "name"):
        if dep.pointer.get(key):
            names.add(str(dep.pointer[key]))
    return names


def normalise(dep: Deployment, recorded: str, shas: tuple = ()) -> str:
    """Read a (possibly legacy) journal path as a canonical one. `shas`
    (the entry's before/after) settle a bare path that exists in neither
    tree any more: it belongs to whichever repository holds its blobs."""
    path = recorded
    if ":" in path and not path.startswith("/") and "/" not in path.split(":", 1)[0]:
        repo, rest = path.split(":", 1)
        if repo == "criterion":
            return WC + rest
        if repo in _project_names(dep):  # the project's own files, wherever its folder now is (BUG-000067)
            return rest
        return path  # another repository: kept as recorded, not verifiable here
    if path.startswith("/"):
        try:
            return canonical(dep, path)
        except JournalError:
            return path
    if path.startswith(WC):
        return path
    in_wc, in_project = (dep.root / path).exists(), (dep.project_root / path).exists()
    if in_project and not in_wc:
        return path
    if not in_wc and not in_project:
        for sha in shas:
            if sha and blob_exists(dep.project_root, sha) and not blob_exists(dep.root, sha):
                return path
    return WC + path  # the pre-0.38 schema's paths were working-copy relative


def locate(dep: Deployment, path: str) -> tuple[Path, str] | None:
    """(repository, path inside it) for a canonical journal path."""
    if path.startswith(WC):
        return dep.root, path[len(WC) :]
    if dep.standalone or ":" in path.split("/", 1)[0] or path.startswith("/"):
        return None  # a bare working copy has no project files to check
    return dep.project_root, path


# --- reading -------------------------------------------------------------
def sources(dep: Deployment) -> list[str]:
    """Every file the journal is read from, criterion-relative: the legacy
    single file first, then each shard, live or zipped, in a stable order.

    A shard and its archive side by side are read once when one holds the
    other's lines and more (a rotation stopped between zipping and removing:
    the longer is read), and both when they differ (a writer that does not
    know archives opened the shard again after it was zipped): no line is
    ever hidden."""
    store = store_for(dep)
    shards = store.list(SHARDS, ".jsonl")
    live = set(shards)
    found = list(shards)
    for rel in store.list(SHARDS, ".jsonl" + ARCHIVE):
        shard = rel.removesuffix(ARCHIVE)
        if shard not in live:
            found.append(rel)
            continue
        zipped, open_ = source_text(dep, rel), store.read(shard) or ""
        if open_.startswith(zipped):
            continue  # the shard holds every archived line
        if zipped.startswith(open_):
            found.remove(shard)  # the archive holds every line the shard does
        found.append(rel)
    return [*store.list(LEGACY), *sorted(found)]


def source_text(dep: Deployment, rel: str) -> str:
    """One source's text: a shard's own, or the shard a zipped archive holds."""
    store = store_for(dep)
    if rel.endswith(ARCHIVE):
        from catalyst import rotation

        data = store.read_bytes(rel)
        return rotation.unzip_text(data) if data else ""
    return store.read(rel) or ""


def texts(dep: Deployment) -> list[str]:
    """The raw text of every journal source (ID allocation scans it)."""
    return [source_text(dep, rel) for rel in sources(dep)]


def _source(dep: Deployment, rel: str) -> list[tuple[str, dict | None, str]]:
    name = rel.removeprefix("development/")
    out = []
    for n, line in enumerate(source_text(dep, rel).splitlines(), 1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
            out.append((f"{name}:{n}", entry if isinstance(entry, dict) else None, line))
        except json.JSONDecodeError:
            out.append((f"{name}:{n}", None, line))
    return out


def _changes(entry: dict | None) -> list[tuple[str, object, object]]:
    return [
        (str(f["path"]), f.get("before"), f.get("after"))
        for f in (entry or {}).get("files", []) or []
        if isinstance(f, dict) and "path" in f and not f.get("superseded")
    ]


def read(dep: Deployment) -> list[tuple[str, dict | None, str]]:
    """(where, entry or None if malformed, raw line); `where` is
    `<source>:<line>` (`journal.jsonl:12`, `journal/ada@k3j9q2/2026-10.jsonl:3`).

    Sources are merged in causal order, never by clock alone: a source's own
    order is kept, and the next entry is the earliest one ready — each of its
    files starts from that file's state so far (`before` = the last `after`)
    or, for a file not seen yet, from a state no pending entry produces. When
    none is ready (merged concurrent work), the earliest of all, after the
    source that produces the state it waits for. Timestamps only break ties,
    so a skewed clock cannot reorder a chain."""
    queues = [_source(dep, rel) for rel in sources(dep)]
    if len(queues) == 1:
        return queues[0]
    floor = datetime.datetime.min.replace(tzinfo=datetime.UTC)
    keyed = []
    for i, rows in enumerate(queues):
        last, out = floor, []
        for row in rows:
            t = _entry_time(row[1]) if row[1] else None
            last = max(last, t) if t else last  # an unreadable timestamp sorts with the one before it
            out.append(((last, i), row, _changes(row[1])))
        keyed.append(out)
    pending = collections.Counter((path, after) for rows in keyed for _, _, ch in rows for path, _, after in ch)
    heads, state, merged = [0] * len(keyed), {}, []

    def fits(path: str, before: object) -> bool:
        if path in state:
            return state[path] == before
        return before is None or not pending[(path, before)]

    def unmet(changes: list[tuple[str, object, object]]) -> set[tuple[str, object]]:
        """The states an entry waits for; a file it changes twice chains on its own earlier change first."""
        own: dict[str, object] = {}
        out = set()
        for path, before, after in changes:
            if not (own[path] == before if path in own else fits(path, before)):
                out.add((path, before))
            own[path] = after
        return out

    def providers(s: int) -> set[int]:
        """The other sources that will produce a state the next entry of source `s` waits for. A state the entry
        produces itself (a file it recorded unchanged) is not waited for from a source producing it later, unless the
        file was seen in another state: then it took in that source's version."""
        when, _, own = keyed[s][heads[s]]
        needs, made = unmet(own), {(p, a) for p, _, a in own}
        return {
            k
            for k, rows in enumerate(keyed)
            if k != s
            and any(
                (p, a) in needs and ((p, a) not in made or p in state or t[0] <= when[0])
                for t, _, ch in rows[heads[k] :]
                for p, _, a in ch
            )
        }

    while True:
        ready, waiting = [], []
        for i, rows in enumerate(keyed):
            if heads[i] < len(rows):
                key, _, changes = rows[heads[i]]
                (waiting if unmet(changes) else ready).append((key, i))
        if not ready and not waiting:
            return merged
        first = min(ready + waiting)
        if first in ready:
            _, i = first
        elif not ready:
            # Every next entry waits: concurrent work, and what was made of it. The earliest goes first, unless what it
            # waits for comes from another source (a merge's entry, written in the same second as the edit it took in,
            # or by a slower clock): that one goes before it. Two that wait for each other (one restores an old content)
            # are no cause of one another: time decides.
            seen = {first[1]}
            while helping := [w for w in waiting if w[1] in providers(first[1]) - seen and not providers(w[1]) & seen]:
                first = min(helping)
                seen.add(first[1])
            _, i = first
        else:
            # The earliest entry waits. Another source overtakes it only if that source will produce the state it
            # waits for (causality beats clocks); if only its own later entries do (an old journal out of causal
            # order), it takes its turn in time, and an unrelated source's later entries stay after it.
            sources_of = providers(first[1])
            helping = [r for r in ready if r[1] in sources_of]
            _, i = min(helping) if helping else (min(ready) if sources_of else first)
        _, row, changes = keyed[i][heads[i]]
        heads[i] += 1
        for path, _, after in changes:
            state[path] = after
            pending[(path, after)] -= 1
        merged.append(row)


# --- writing -------------------------------------------------------------
def machine() -> str:
    """This machine's id in shard names: random, created once in
    `$CATALYST_HOME/machine`, never derived from the host name."""
    path = project_file.home() / "machine"
    try:
        value = path.read_text(encoding="utf-8").strip()
        if re.fullmatch(r"[a-z0-9]{4,32}", value):
            return value
    except OSError:
        pass
    value = "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(6))
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        return machine()  # another process created it first
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(value + "\n")
    return value


def actor_slug(actor: str) -> str:
    slug = re.sub(r"[^a-z0-9._-]+", "-", str(actor).strip().lower()).strip("-.")
    return slug[:64] or "unknown"


def _period(entry: dict) -> str:
    """The period an entry's shard is named after, by `[rotation.journal] period`: its timestamp's day, ISO week or
    month, or `journal` when shards rotate by size alone."""
    from catalyst import rotation, settings

    period = settings.load()["rotation"]["journal"]["period"]
    if period == "none":
        return "journal"
    try:
        when = parse_time(str(entry.get("timestamp", "")))
    except (ValueError, TypeError):
        when = parse_time(now())
    return rotation.period_key(when, period)


def shard(entry: dict, dep: Deployment | None = None) -> str:
    """The shard an entry is appended to (relative to the criterion): its actor's on this machine, for its period;
    with `dep`, the next part of that period when the current one reached `[rotation.journal] max_mib`."""
    folder = f"{SHARDS}/{actor_slug(str(entry.get('actor', '')))}@{machine()}"
    base = _period(entry)
    first = f"{folder}/{base}.jsonl"
    if dep is None:
        return first
    from catalyst import rotation, settings

    limit = settings.load()["rotation"]["journal"]["max_mib"] * rotation.MIB
    store = store_for(dep)
    parts = re.compile(re.escape(base) + r"(?:\.(\d{3,}))?\.jsonl(?:\.zip)?$")
    taken = [int(m.group(1) or 1) for rel in store.list(folder) if (m := parts.fullmatch(rel.rsplit("/", 1)[-1]))]
    n = max(taken, default=1)
    rel = first if n == 1 else f"{folder}/{base}.{n:03d}.jsonl"
    current = store.read_bytes(rel)
    if current is None and store.read_bytes(rel + ARCHIVE) is None:
        return rel  # a new shard
    if current is not None and (not limit or len(current) < limit):
        return rel
    return f"{folder}/{base}.{n + 1:03d}.jsonl"


ARCHIVES_SINCE = (0, 136, 0)
"""The first kernel whose every journal reader reads a zipped shard: a deployment on an older kernel is never
archived, so no catalyst it runs can miss an archived line."""


def _reads_archives(version: str) -> bool:
    """Whether a catalyst of this version reads zipped shards; an unreadable version does not."""
    found = re.match(r"^v?(\d+)\.(\d+)\.(\d+)", version.strip())
    return bool(found) and tuple(int(x) for x in found.groups()) >= ARCHIVES_SINCE


def archives_allowed(dep: Deployment) -> bool:
    """Whether every catalyst that reads this criterion reads zipped shards: only then are closed shards archived.

    The deployment's own kernel must (`catalyst.toml`'s `kernel_version`, else the criterion's `version.txt`), and,
    for a criterion shared through git, so must the shared branch's, as last fetched: its pull requests are checked
    by the base branch's own catalyst, to which an archived shard would otherwise look deleted. A shared branch not
    fetched yet is not known to, nor is a `catalyst serve` server, whose version this machine does not know."""
    from catalyst import criterion
    from catalyst.store import share_driver

    version = str(dep.pointer.get("kernel_version") or "")
    if not version:
        try:
            version = (dep.root / "version.txt").read_text(encoding="utf-8")
        except OSError:
            return False
    if not _reads_archives(version):
        return False
    driver = share_driver(dep)
    if driver == "local":
        return True
    if driver != "git":
        return False
    return _reads_archives(git(dep.root, "show", f"origin/{criterion.shared_branch(dep)}:version.txt", check=False))


def archive_closed(dep: Deployment, current: str) -> list[str]:
    """Zip this actor's shards on this machine other than `current`, the one just appended to (call with the
    journal lock held): their period ended or they reached their size. Returns the archives written; none while a
    catalyst that reads this criterion may predate archives (`archives_allowed`): they are zipped once none does."""
    folder = current.rsplit("/", 1)[0]
    store = store_for(dep)
    closed = [rel for rel in store.list(folder, ".jsonl") if rel != current and rel.rsplit("/", 1)[0] == folder]
    if not closed or not archives_allowed(dep):
        return []
    return [store.archive(rel) for rel in closed]


def journal_lock(dep: Deployment):
    """Held around every append: read the last states, then write."""
    return store_for(dep).lock("journal", stale=LOCK_STALE, error=JournalError)


def via(environ=None) -> str:
    """How the change being journaled is made: `CATALYST_VIA` when it says
    `agent` or `person`, else `agent` inside an agent's session, else `person`."""
    env = os.environ if environ is None else environ
    said = str(env.get(VIA_VARIABLE, "")).strip().lower()
    if said in ("agent", "person"):
        return said
    return "agent" if any(env.get(v) for v in AGENT_VARIABLES) else "person"


def write(dep: Deployment, entry: dict) -> str:
    """Append one entry to its shard (call with the journal lock held);
    returns the shard, criterion-relative. Every entry goes through here, so
    here it gets how it was made (`via`) and its signer's roles (`role_ids`)."""
    from catalyst import provider

    entry.setdefault("via", via())
    held = provider.recorded_roles(dep, str(entry.get("actor"))) if entry["via"] != "server" else None
    if held is not None:
        entry.setdefault("role_ids", held)
    rel = shard(entry, dep)
    store_for(dep).append(rel, json.dumps(entry, ensure_ascii=False))
    with contextlib.suppress(OSError):  # an archive that cannot be written leaves the shard, to be zipped next time
        archive_closed(dep, rel)
    return rel


_NORMAL: dict[tuple, str] = {}


def entry_path(dep: Deployment, entry: dict, f: dict) -> str:
    """A file's canonical path: as written when the entry is CLI-written
    (already canonical), else normalised from its legacy form (once per
    process: every reader of the journal asks for the same entries)."""
    if str(entry.get("writer", "")).startswith("catalyst/"):
        return str(f["path"])
    key = (str(dep.root), str(dep.project_root), str(f["path"]), f.get("before"), f.get("after"))
    if key not in _NORMAL:
        _NORMAL[key] = normalise(dep, str(f["path"]), (f.get("before"), f.get("after")))
    return _NORMAL[key]


_KEPT: dict[tuple, list] = {}
_CHECKED: set[tuple] = set()


def _read_kept(dep: Deployment) -> tuple[tuple, list[tuple[str, dict | None, str]]]:
    """`read`, kept for the process while no source changes, with the key that says which state it is of."""
    stamps = []
    for rel in sources(dep):
        try:
            st = (dep.root / rel).stat()
            stamps.append((rel, st.st_size, st.st_mtime_ns))
        except OSError:
            stamps.append((rel, -1, -1))
    key = (str(dep.root), str(dep.project_root), tuple(stamps))
    if key not in _KEPT:
        entries = read(dep)
        _KEPT.clear()  # one deployment's journal at a time
        _CHECKED.clear()
        _KEPT[key] = entries
    return key, _KEPT[key]


def read_checked(dep: Deployment) -> list[tuple[str, dict | None, str]]:
    """`read`, with every blob the entries name looked up in one
    `cat-file --batch-check` per repository; kept for the process while no
    source changes (check, verify and unrecorded all read the journal)."""
    key, entries = _read_kept(dep)
    if key not in _CHECKED:
        shas = {
            f.get(k)
            for _, e, _ in entries
            for f in (e or {}).get("files", []) or []
            if isinstance(f, dict)
            for k in ("before", "after")
        }
        for repo in (dep.root, dep.project_root):
            prefetch(repo, shas)
        _CHECKED.add(key)
    return entries


def last_after(dep: Deployment) -> dict[str, str | None]:
    """Each journaled path's blob after its last entry."""
    return {path: after for path, (after, _) in last_entries(dep).items()}


def last_entries(dep: Deployment) -> dict[str, tuple[str | None, str]]:
    """Each journaled path's blob after its last entry, and that entry's timestamp as written. It looks up no blob:
    every write asks this, and the lookup takes longer with every entry the journal ever had."""
    last: dict[str, tuple[str | None, str]] = {}
    _, entries = _read_kept(dep)
    for _, entry, _ in entries:
        for f in (entry or {}).get("files", []) or []:
            # a superseded file is history recorded after the fact, not the file's current state
            if isinstance(f, dict) and "path" in f and not f.get("superseded"):
                last[entry_path(dep, entry, f)] = (f.get("after"), str(entry.get("timestamp", "")))
    return last


# --- pinning -------------------------------------------------------------
def redacted_in(repo: Path) -> set[str]:
    """The blobs the journal of `repo` says are redacted (R3.7, decision A5):
    every `redact` entry's `redacted` list. For a product repository, its
    criterion's journal is read."""
    import project_file

    roots = [repo]
    criterion = project_file.resolve(repo) if project_file.is_project(repo) else None
    if criterion is not None:
        roots.append(criterion)
    found: set[str] = set()
    for root in roots:
        sources = [root / "development" / "journal.jsonl", *sorted((root / "development" / "journal").rglob("*.jsonl"))]
        for source in sources:
            if not source.is_file():
                continue
            for line in source.read_text(encoding="utf-8", errors="replace").splitlines():
                if '"redact"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict) and entry.get("action") == "redact":
                    found |= {s for s in entry.get("redacted") or [] if isinstance(s, str)}
    return found


def unpin(repo: Path, shas: set[str]) -> bool:
    """Take blobs out of the pins. The pin ref is rewritten as one commit
    without history: an older pin commit would keep the blob reachable.
    Returns whether anything changed."""
    have = pinned(repo)
    if not have & shas:
        return False
    tree = git(repo, "mktree", input="".join(f"100644 blob {s}\t{s}\n" for s in sorted(have - shas)))
    commit = git(
        repo,
        "-c",
        "user.name=catalyst",
        "-c",
        "user.email=catalyst@localhost",
        "commit-tree",
        tree,
        "-m",
        f"catalyst journal: redact {len(have & shas)} blob(s)",
    )
    git(repo, "update-ref", PIN_REF, commit)
    return True


def pinned(repo: Path) -> set[str]:
    """The blobs refs/catalyst/journal pins in `repo`'s repository.

    `--full-tree`: the pins sit at the tree's top level, and a plain `ls-tree`
    run from a project below the repository's top level (a monorepo) lists
    only that subfolder's entries, so every pin would read as missing.
    """
    return _pins(repo)[1]


def _pins(repo: Path) -> tuple[str, set[str]]:
    """The pin ref's commit ("" without one) and the blobs that very commit pins."""
    parent = git(repo, "rev-parse", "--verify", "-q", PIN_REF, check=False)
    if not parent:
        return "", set()
    listing = git(repo, "ls-tree", "--full-tree", parent)
    return parent, {line.split("\t", 1)[1] for line in listing.splitlines() if "\t" in line}


_EXISTS: dict[tuple[str, str], bool] = {}


def prefetch(repo: Path, shas) -> None:
    """Look up many blobs with one `git cat-file --batch-check`, so verify
    costs one process per repository rather than one per blob."""
    todo = sorted({s for s in shas if s and (str(repo), s) not in _EXISTS})
    if not todo:
        return
    res = proc.run(["git", "-C", str(repo), "cat-file", "--batch-check"], input="".join(f"{s}\n" for s in todo))
    if res.returncode != 0:
        return
    for sha, line in zip(todo, res.stdout.splitlines()):
        _EXISTS[(str(repo), sha)] = line.split()[1:2] == ["blob"]


def blob_exists(repo: Path, sha: str) -> bool:
    key = (str(repo), sha)
    if not object_id(sha):
        return False  # never hand a (merged, third-party) value to git as is
    if key not in _EXISTS:
        res = proc.git(repo, "cat-file", "-e", f"{sha}^{{blob}}")
        _EXISTS[key] = res.returncode == 0
    return _EXISTS[key]


def current_hashes(repo: Path, rels: list[str], store: bool = False) -> dict[str, str | None]:
    """Current blob hashes of many files with one `git hash-object`; with `store`, the blobs are written too."""
    present = [r for r in rels if (repo / r).is_file()]
    out: dict[str, str | None] = dict.fromkeys(rels)
    if present:
        # absolute paths: --stdin-paths reads them from the repository's top level, not
        # from -C, which is wrong for a project below the top level (a monorepo)
        res = proc.run(
            ["git", "-C", str(repo), "hash-object", *(["-w"] if store else []), "--stdin-paths"],
            input="".join(f"{(repo / r).resolve()}\n" for r in present),
        )
        if res.returncode == 0:
            out.update(zip(present, res.stdout.split()))
    return out


def pin(repo: Path, shas: set[str]) -> int:
    """Add blobs to refs/catalyst/journal; returns how many were new."""
    parent, have = _pins(repo)
    gone = redacted_in(repo)  # never pinned again once redacted
    new = {s for s in shas if s and s not in have and s not in gone and blob_exists(repo, s)}
    if not new:
        return 0
    for attempt in range(5):  # compare-and-swap: a concurrent pin never loses blobs
        if attempt:  # another writer moved the ref since it was read
            parent, have = _pins(repo)
        tree_in = "".join(f"100644 blob {s}\t{s}\n" for s in sorted(have | new))
        tree = git(repo, "mktree", input=tree_in)
        cmd = ["-c", "user.name=catalyst", "-c", "user.email=catalyst@localhost", "commit-tree", tree]
        if parent:
            cmd += ["-p", parent]
        commit = git(repo, *cmd, "-m", f"catalyst journal: pin {len(new)} blob(s)")
        res = subprocess.run(
            ["git", "-C", str(repo), "update-ref", PIN_REF, commit, parent or "0" * 40],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        if res.returncode == 0:
            if not parent:  # never silent: this writes into the repository's .git
                print(
                    f"catalyst: created {PIN_REF} in {repo} (pins the blobs the journal records so "
                    f"`git gc` keeps them; local only unless `journal pin --share`)",
                    file=sys.stderr,
                )
            return len(new)
    raise JournalError(f"could not update {PIN_REF} in {repo} (concurrent writers)")


# --- append --------------------------------------------------------------
ARTIFACT_ID_RE = re.compile(r"\b[A-Za-z]+(?:-[A-Z]+)?-\d{3,6}\b")  # REQ-000001, br-AUTH-000001, RECON-000002


@dataclass
class AppendRequest:
    command: str
    action: str
    artifact: str
    targets: list[str]
    intent: list[str]
    files: list[str]
    actor: str
    allow_unchanged: bool = False
    # files regenerated from others (indexes): one already in the state its last entry records (another writer
    # regenerated and journaled it first) is left out, never refused (BUG-000082)
    derived: list[str] = field(default_factory=list)
    # empty: stamped when written, under the journal lock, so append order is time order (BUG-000061); a
    # request stamped when built could be overtaken by one built later and read back after it
    timestamp: str = ""
    tier: str | None = None
    # fields a verb adds to its entry (`proposed_by`, `proposal`: a proposal accepted, design 26)
    extra: dict | None = None


def head_blob(repo: Path, rel: str) -> str | None:
    """The file's committed state: what it was before its first journal entry. A criterion joined through a server
    has no commit: there it is the version last shared (REQ-000144)."""
    # ./ makes the path relative to `repo`, not the repository's top level
    committed = git(repo, "rev-parse", "-q", "--verify", f"HEAD:./{rel}", check=False)
    return committed or _shared_blob(repo, rel)


def has_commit(repo: Path) -> bool:
    """Whether `repo` has a commit: a working copy being installed has none, and nothing to ask it for."""
    return bool(git(repo, "rev-parse", "-q", "--verify", "HEAD", check=False))


def _shared_blob(repo: Path, rel: str) -> str | None:
    """The version of `rel` this criterion last had from, or gave to, its server (`serve.ServeShare`'s record)."""
    from catalyst.lock import state_dir

    try:
        files = json.loads((state_dir(repo) / "serve.json").read_text(encoding="utf-8")).get("files")
    except (OSError, ValueError, AttributeError):
        return None
    sha = files.get(rel) if isinstance(files, dict) else None
    return sha if isinstance(sha, str) and blob_exists(repo, sha) else None


def restore_journaled(dep: Deployment, raws: list[str]) -> None:
    """Put each file back in the state the journal last recorded (else its committed one), removing one it never
    held: what a writing verb whose entry was refused undoes, so nothing it wrote stays unjournaled (BUG-000082)."""
    previous = last_after(dep)
    for raw in dict.fromkeys(raws):
        path = canonical(dep, raw)
        where = locate(dep, path)
        if where is None:
            continue
        repo, rel = where
        blob = previous[path] if path in previous else head_blob(repo, rel)
        target = repo / rel
        if blob:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(
                subprocess.run(
                    ["git", "-C", str(repo), "cat-file", "blob", blob], capture_output=True, check=True
                ).stdout
            )
        elif target.is_file():
            target.unlink()


def append(dep: Deployment, req: AppendRequest) -> dict:
    _validate(req)
    check_tier(dep, req.tier, req)
    with journal_lock(dep):
        return _append(dep, req)


_ID_LIKE = re.compile(r"^[A-Za-z]{1,12}[-.]?[0-9][\w.-]*$")  # REQ-000070, R4.8, ADR-002, a3


def intent_thin(intent: list[str]) -> bool:
    """Whether an intent says too little to tell why (R4.8): fewer than three
    words once IDs and roadmap numbers are left out ("work starts",
    "acceptance met", "R4.8"). An empty intent is not thin: the verb writes
    its own."""
    text = " ".join(intent).strip()
    if not text:
        return False
    words = [w for w in re.findall(r"[\w.-]+", text) if not _ID_LIKE.match(w) and re.search(r"[A-Za-z]{2}", w)]
    return len(words) < 3


def command_known(dep: Deployment, command: str) -> bool:
    """Whether an entry's `command` is one this deployment has (R4.8): a
    command of the deployed §4 or one of its aliases (`/create-<type>`), a
    `catalyst <verb>`, or a tier's name (`chore`, `fix`: FORMAT.md lets an
    entry name its tier as its command). A deployment without §4 knows all."""
    from catalyst import spec, tiers

    name = command.strip()
    if name.startswith("catalyst "):
        return True
    if name in {t.id for t in tiers.tiers_for(dep)}:
        return True
    try:
        s = spec.load_section4(dep)
    except spec.SpecError:
        return True
    bare = name.lstrip("/")
    return bare in s.bullets or bare in s.aliases


def check_tier(
    dep: Deployment,
    tier: str | None,
    req: AppendRequest | None = None,
    targets: list[str] | None = None,
    artifact: str | None = None,
) -> None:
    """The tier is one the active module declares (rr-META-006), and a change
    whose tier needs an artifact names one: its artifact is an ID, or it
    targets one (what `trace` asks of a commit, asked of the entry too) —
    from `req`, or from `targets` and `artifact` (`journal adopt`)."""
    from catalyst import tiers

    try:
        tiers.check(dep, tier)
    except ValueError as exc:
        raise JournalError(str(exc)) from None
    needs = next((t for t in tiers.tiers_for(dep) if t.id == tier and t.needs_artifact), None)
    if req is not None:
        targets, artifact = req.targets, req.artifact
    named = req is not None or targets is not None or artifact is not None
    if needs is not None and named and not (targets or ARTIFACT_ID_RE.search(artifact or "")):
        raise JournalError(
            f"a {tier} change serves an artifact: give --artifact <ID> or --target <ID> "
            f"(a change that needs none is --tier {', '.join(t.id for t in tiers.tiers_for(dep) if not t.needs_artifact) or 'chore'})"
        )


def _validate(req: AppendRequest) -> None:
    if req.action not in ACTIONS:
        raise JournalError(f"action '{req.action}' is not one of {', '.join(ACTIONS)}")
    if not req.intent or not all(i.strip() for i in req.intent):
        raise JournalError("at least one non-empty --intent is required: the goal, not a label")
    if not req.files and not req.derived:
        raise JournalError("at least one --file is required")
    if not all(str(f).strip() for f in req.files):
        raise JournalError("an empty --file names no file")
    if req.timestamp:
        parse_time(req.timestamp)


def _append(dep: Deployment, req: AppendRequest) -> dict:
    previous = last_after(dep)
    files, to_pin = [], {}
    named = {canonical(dep, raw) for raw in req.files}
    derived = {canonical(dep, raw) for raw in req.derived} - named
    wanted: dict[str, tuple[str, Path, str]] = {}  # path -> (as named, repository, path in it)
    for raw in [*req.files, *req.derived]:
        path = canonical(dep, raw)
        if Path(os.path.abspath(raw)).is_dir():
            raise JournalError(f"{raw} is a directory: name each file")
        if path in wanted:
            continue  # the same file named twice (or under two spellings)
        where = locate(dep, path)
        if where is None:
            raise JournalError(f"{raw} cannot be journaled from this deployment")
        wanted[path] = (raw, *where)
    by_repo: dict[Path, list[str]] = {}
    for _, repo, rel in wanted.values():
        by_repo.setdefault(repo, []).append(rel)
    # one git process per repository, not two per file: an install names every file it writes (BUG-000107)
    hashes = {repo: current_hashes(repo, rels, store=True) for repo, rels in by_repo.items()}
    # asked only of a repository with a file the journal does not know yet
    committed = {repo: has_commit(repo) for repo in {r for p, (_, r, _) in wanted.items() if p not in previous}}
    for path, (raw, repo, rel) in wanted.items():
        if path in previous:
            before = previous[path]
        else:
            before = head_blob(repo, rel) if committed[repo] else _shared_blob(repo, rel)
        after = hashes[repo][rel]
        if after is None and (repo / rel).is_file():  # the batch failed: ask for this file alone, which says why
            after = git(repo, "hash-object", "-w", "--", rel)
        if after:
            _EXISTS[(str(repo), after)] = True  # written now: never trust a stale "absent"
        if before is None and after is None:
            hint = f"; did you mean {WC}{raw}?" if (dep.root / raw).is_file() else ""
            raise JournalError(
                f"{raw} does not exist and was never journaled or committed (a criterion file is named "
                f"absolute or as {WC}<path>, a project file relative to the project){hint}"
            )
        if before == after and path in derived:
            continue  # regenerated to the state already journaled: nothing of this change to record
        if before == after and not req.allow_unchanged:
            raise JournalError(
                f"{path} is unchanged since its last journaled state (pass --allow-unchanged if that is intended)"
            )
        files.append({"path": path, "before": before, "after": after})
        if after:
            to_pin.setdefault(repo, set()).add(after)
    if not files:
        raise JournalError("nothing to journal: every file is in the state its last entry records")
    entry = {
        "timestamp": req.timestamp or now(),
        "actor": req.actor,
        "command": req.command,
        "action": req.action,
        "artifact": req.artifact,
        "targets": req.targets,
        "intent": req.intent,
        "files": files,
        "writer": f"catalyst/{__version__}",
    }
    if req.tier:
        entry["tier"] = req.tier
    for key, value in (req.extra or {}).items():
        entry.setdefault(key, value)
    for repo, shas in to_pin.items():  # pin first: a failed pin leaves no entry behind
        pin(repo, shas)
    write(dep, entry)
    return entry


def redact(dep: Deployment, shas: list[str], intent: list[str], actor: str, tier: str | None = None) -> dict:
    """Redact content the journal names (R3.7, decision A5): one `redact`
    entry naming the blobs, and the blobs out of the pins of the criterion
    and of the product repository. No entry, hash or commit is rewritten; a
    commit holding the file may still hold the blob (see the CLI)."""
    if not intent or not all(i.strip() for i in intent):
        raise JournalError("at least one non-empty --intent is required: why the content is redacted")
    named: dict[str, set[str]] = {}
    for _, entry, _ in read(dep):
        for f in (entry or {}).get("files", []) or []:
            if isinstance(f, dict):
                for sha in (f.get("before"), f.get("after")):
                    if sha:
                        named.setdefault(sha, set()).add(str(f.get("path")))
        for path, sides in ((entry or {}).get("versions") or {}).items():  # a merge's versions (REQ-000145)
            for sha in filter(None, sides.values()):
                named.setdefault(sha, set()).add(str(path))
    wanted = list(dict.fromkeys(shas))
    unknown = [s for s in wanted if s not in named]
    if unknown:
        raise JournalError(f"not a blob the journal names: {', '.join(unknown)} (full 40-character hashes)")
    check_tier(dep, tier)
    entry = {
        "timestamp": now(),
        "actor": actor,
        "command": "catalyst journal redact",
        "action": "redact",
        "artifact": "journal",
        "targets": [],
        "intent": intent,
        "files": [],
        "redacted": wanted,
        "writer": f"catalyst/{__version__}",
    }
    if tier:
        entry["tier"] = tier
    write(dep, entry)
    repos = [dep.root] + ([] if dep.standalone else [dep.project_root])
    entry["unpinned_in"] = [r.name for r in dict.fromkeys(repos) if unpin(r, set(wanted))]
    entry["paths"] = sorted({p for s in wanted for p in named[s]})
    return entry


def unjournaled(dep: Deployment) -> list[str]:
    """Journal paths whose current content differs from their last entry."""
    last = last_after(dep)
    by_repo: dict[Path, dict[str, str]] = {}
    for path in last:
        where = locate(dep, path)
        if where is not None:
            by_repo.setdefault(where[0], {})[where[1]] = path
    changed = []
    for repo, rels in by_repo.items():
        for rel, current in current_hashes(repo, list(rels)).items():
            if current != last[rels[rel]]:
                changed.append(rels[rel])
    return sorted(changed)


# --- verify --------------------------------------------------------------
@dataclass
class Issue:
    level: str
    code: str
    at: str  # `<source>:<line>`, "" when about the journal as a whole
    message: str
    legacy: bool = False  # about an entry not written by the catalyst CLI
    path: str | None = None  # the file an issue is about, when it is about one

    def __str__(self) -> str:
        where = self.at or "journal"
        return f"{self.level.upper():7} {self.code:18} {where}: {self.message}"


def verify(dep: Deployment) -> list[Issue]:
    issues: list[Issue] = []
    last: dict[str, tuple[str | None, str, bool]] = {}  # path -> (after, where, cli-written)
    seen: dict[str, set] = {}  # path -> every after recorded
    first: dict[str, str | None] = {}  # path -> its state before its first entry
    prev_t: datetime.datetime | None = None
    pins: dict[Path, set[str]] = {}

    def level(strict: bool) -> str:
        return "error" if strict else "warning"

    entries = read_checked(dep)
    redacted = {
        s
        for _, e, _ in entries
        if isinstance(e, dict) and e.get("action") == "redact"
        for s in e.get("redacted") or []
        if isinstance(s, str)
    }

    for n, entry, _ in entries:
        if entry is None:
            issues.append(Issue("error", "malformed", n, "not a JSON object"))
            continue
        if entry.get("action") == "redact":  # history, never a problem: what was removed, by whom, why
            count = len(entry.get("redacted") or [])
            issues.append(Issue("note", "redacted", n, f"{count} blob(s) redacted by {entry.get('actor')}"))
        cli = str(entry.get("writer", "")).startswith("catalyst/")
        missing = [k for k in REQUIRED if k not in entry]
        if missing:
            issues.append(Issue(level(cli), "schema", n, f"missing {', '.join(missing)}", not cli))
        t = _entry_time(entry)
        if t is None:
            issues.append(
                Issue(level(cli), "schema", n, f"timestamp '{entry.get('timestamp')}' is not ISO 8601", not cli)
            )
        elif prev_t is not None and t < prev_t:
            # expected after a merge: each side's entries keep their own order
            issues.append(
                Issue("warning", "time-order", n, f"{entry.get('timestamp')} is earlier than a previous entry", not cli)
            )
        if t is not None and (prev_t is None or t > prev_t):
            prev_t = t
        for f in entry.get("files", []) or []:
            if not isinstance(f, dict) or "path" not in f:
                continue
            recorded = str(f["path"])
            if recorded.startswith("/"):
                issues.append(
                    Issue("warning", "absolute-path", n, f"{recorded} is machine-specific (INV-1, INV-6)", not cli)
                )
            before, after = f.get("before"), f.get("after")
            path = entry_path(dep, entry, f)
            superseded = bool(f.get("superseded"))  # adopted history, outside the chain
            if not superseded:
                first.setdefault(path, before)
            if not superseded and path in last and last[path][0] != before:
                # the state before the first entry was never an `after`: two people who both started from it, each
                # in a shard of their own, forked there (REQ-000144)
                started = before == first[path] and last[path][1].rsplit(":", 1)[0] != n.rsplit(":", 1)[0]
                if (before is not None and before in seen[path]) or started:
                    # both sides of a merge edited this file from the same
                    # earlier state: a fork, resolved by a later entry
                    issues.append(
                        Issue(
                            "note",
                            "concurrent-edit",
                            n,
                            f"{path}: edited from an earlier state than {last[path][1]} (merged work)",
                            not cli,
                        )
                    )
                else:
                    issues.append(
                        Issue(
                            level(cli),
                            "chain",
                            n,
                            f"{path}: before {str(before)[:10]} != after {str(last[path][0])[:10]} at {last[path][1]}",
                            not cli,
                        )
                    )
            where = locate(dep, path)
            if where is not None:
                repo = where[0]
                for sha in (before, after):
                    if sha and sha in redacted:
                        continue  # redacted (R3.7): gone on purpose, reported once below
                    if sha and not blob_exists(repo, sha):
                        # a before inherited from a legacy entry carries that entry's gap
                        inherited = sha == before and path in last and not last[path][2]
                        strict = cli and not inherited
                        issues.append(
                            Issue(
                                level(strict),
                                "missing-blob",
                                n,
                                f"{path}: blob {sha[:10]} is not in {repo.name}'s object store"
                                + (" (inherited from a pre-CLI entry)" if inherited else ""),
                                not strict,
                            )
                        )
                if cli and after and after not in redacted:
                    if repo not in pins:
                        pins[repo] = pinned(repo)
                    if after not in pins[repo]:
                        issues.append(
                            Issue(
                                "warning",
                                "unpinned",
                                n,
                                f"{path}: blob {after[:10]} is not pinned — `catalyst journal pin`",
                            )
                        )
            if not superseded:
                last[path] = (after, n, cli)
            seen.setdefault(path, {None}).update({before, after})

    by_repo: dict[Path, list[str]] = {}
    for path in last:
        where = locate(dep, path)
        if where is not None:
            by_repo.setdefault(where[0], []).append(where[1])
    current_by = {repo: current_hashes(repo, rels) for repo, rels in by_repo.items()}
    for path, (after, n, cli) in sorted(last.items()):
        where = locate(dep, path)
        if where is None:
            continue
        repo, rel = where
        current = current_by[repo][rel]
        if current != after and path.rsplit("/", 1)[-1] not in NOISE:
            state = "deleted" if current is None else "changed"
            issues.append(
                Issue(level(cli), "unjournaled", n, f"{path} {state} since its last journal entry", not cli, path=path)
            )
    return issues


# --- restore -------------------------------------------------------------
def restore(dep: Deployment, timestamp: str, out: Path) -> tuple[list[str], list[str]]:
    """Materialise every journaled path as of `timestamp` into `out`.
    Returns (restored paths, paths whose blob is missing)."""
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise JournalError(f"{out} exists and is not an empty directory — restore never overwrites")
    until = parse_time(timestamp)
    state: dict[str, str | None] = {}
    later_before: dict[str, str | None] = {}  # a file first journaled after `until`: its `before`
    for _, entry, _ in read(dep):
        t = _entry_time(entry) if entry else None
        if entry is None or t is None:
            continue
        for f in entry.get("files", []) or []:
            if not (isinstance(f, dict) and "path" in f) or f.get("superseded"):
                continue
            path = entry_path(dep, entry, f)
            if t <= until:
                state[path] = f.get("after")
            else:
                later_before.setdefault(path, f.get("before"))
    for path, sha in later_before.items():
        state.setdefault(path, sha)
    restored, missing = [], []
    gone = redacted_in(dep.root)
    for path, sha in sorted(state.items()):
        where = locate(dep, path)
        if sha is None or where is None:
            continue
        repo = where[0]
        if not object_id(sha) or sha in gone:
            missing.append(path)  # a redacted blob is never restored, even while git still has it
            continue
        res = subprocess.run(["git", "-C", str(repo), "cat-file", "blob", sha], capture_output=True)
        if res.returncode != 0:
            missing.append(path)
            continue
        target = out / path
        if not os.path.abspath(target).startswith(os.path.abspath(out) + os.sep):
            missing.append(path)  # would escape the side directory
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(res.stdout)
        restored.append(path)
    return restored, missing


def pin_all(dep: Deployment) -> dict[str, int]:
    """Pin every blob any entry references (backfill)."""
    wanted: dict[Path, set[str]] = {}
    for _, entry, _ in read(dep):
        for f in (entry or {}).get("files", []) or []:
            if not isinstance(f, dict) or "path" not in f:
                continue
            where = locate(dep, entry_path(dep, entry, f))
            if where is None:
                continue
            for sha in (f.get("before"), f.get("after")):
                if sha:
                    wanted.setdefault(where[0], set()).add(sha)
    return {repo.name: pin(repo, shas) for repo, shas in wanted.items()}
