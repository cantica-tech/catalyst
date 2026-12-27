"""Landing, phase 2 (design `docs/design/33` §3, fw-STRUCTURE-000024): the
server lands what it accepted in the criterion's repository.

Every batch `catalyst serve` accepts is held (`held`), with its signer and
roles. A tick (`catalyst serve landing tick`, and a thread while the server
runs, once connected):

1. takes in the shared branch: a file whose tip differs from the server's,
   and that no pending landing holds, becomes a server batch;
2. matches each held batch to the landing policy's first rule
   (fw-STRUCTURE-000023) and groups them (`change`, `session`, `window`);
3. lands a group: one commit on a topic branch from the shared branch's tip,
   built in a bare workspace beside the database (author the server,
   `Signed-off-by` per signer), pushed, and a pull request opened. A file the
   shared branch changed since the batch's base is a conflict: nothing is
   pushed, the landing is `conflict`, for a human (L4);
4. follows each open landing: it merges when its rule says `review: none` and
   `merge: auto` and the check passes, else waits, until merged or closed on
   the host.

The target and the credential's command are the server's meta (`serve landing
connect`); the token is read from its command at each tick, never stored.
Forges: `github`, `gitlab`, `forgejo` (the hosted providers, `catalyst.providers`) and `git` (any remote: the server runs `catalyst
check` on the merge result, then merges itself).
"""

from __future__ import annotations

import base64
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from catalyst import merge_record, providers, shared_merge
from catalyst.providers import Opened

TABLES = """
CREATE TABLE IF NOT EXISTS held(seq INTEGER PRIMARY KEY, signer TEXT NOT NULL, roles TEXT NOT NULL,
                                landing INTEGER);
CREATE TABLE IF NOT EXISTS landings(id INTEGER PRIMARY KEY, rule TEXT NOT NULL, branch TEXT NOT NULL,
                                    base TEXT NOT NULL, head TEXT, number TEXT, url TEXT, state TEXT NOT NULL,
                                    review TEXT NOT NULL, merge TEXT NOT NULL, created TEXT NOT NULL,
                                    updated TEXT NOT NULL, note TEXT);
"""
TAKEN_IN = -1  # a held batch that came from the shared branch (or the first push's import): never landed
FOLLOWED = ("open", "waiting-review", "waiting-admin", "check-failed")
PENDING = (*FOLLOWED, "conflict")  # a landing whose files the shared branch does not hold yet (5: the SQL's ?s)
FORGES = (*providers.HOSTED, "git")
SERVER_NAME, SERVER_EMAIL = "catalyst serve", "serve@catalyst.invalid"
ID_FIELD = re.compile(r"^\| \*\*ID\*\* \| `([^`]+)` \|", re.M)


class LandingError(Exception):
    pass


def hold(c, seq: int, user: dict, importing: bool = False) -> None:
    """Hold a batch the server accepted: its signer and roles, for the policy's `who` (call inside the push's
    transaction)."""
    c.execute(
        "INSERT OR REPLACE INTO held(seq, signer, roles, landing) VALUES (?, ?, ?, ?)",
        (
            seq,
            str(user.get("name") or user.get("git_username") or user.get("userid") or ""),
            json.dumps(sorted({str(r) for r in user.get("roles") or []})),
            TAKEN_IN if importing else None,
        ),
    )


def now() -> str:
    return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _epoch(stamp: str) -> float:
    return datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.UTC).timestamp()


# --- git -----------------------------------------------------------------------------------------------------
def _auth(url: str, token: str | None) -> list[str]:
    """git's `-c` for an HTTPS remote with a token, as Basic auth with the token as the password (GitHub's
    `x-access-token` user; GitLab and Forgejo accept any user name with a token); none for SSH or no token."""
    if not token or not url.startswith("https://"):
        return []
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return ["-c", f"http.extraHeader=Authorization: Basic {basic}"]


def git(
    ws: Path, *args: str, input: bytes | None = None, env: dict | None = None, auth: list[str] | tuple[str, ...] = ()
) -> bytes:
    done = subprocess.run(
        ["git", *auth, "-C", str(ws), *args],
        input=input,
        capture_output=True,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0", **(env or {})},
        check=False,
    )
    if done.returncode != 0:
        raise LandingError(f"git {args[0]}: {done.stderr.decode('utf-8', 'replace').strip()}")
    return done.stdout


def tree_of(ws: Path, rev: str) -> dict[str, tuple[str, str]]:
    """{path: (mode, blob)} of a revision's tree."""
    out = {}
    for line in git(ws, "ls-tree", "-r", "-z", rev).split(b"\0"):
        if not line:
            continue
        meta, path = line.split(b"\t", 1)
        mode, kind, sha = meta.decode().split()
        if kind == "blob":
            out[path.decode("utf-8")] = (mode, sha)
    return out


# --- forges --------------------------------------------------------------------------------------------------
class GitForge:
    """Any git remote, no hosting service: a landing's "pull request" is its branch; the server runs `catalyst
    check` on the merge result and merges it itself."""

    def __init__(self, ws: Path, branch: str, auth: list[str], check=None):
        self.ws, self.branch, self.auth = ws, branch, auth
        self._check = check or catalyst_check  # (a checked-out tree) -> whether `catalyst check` passes

    def open(self, head_branch: str, title: str, body: str) -> Opened:
        return Opened(head_branch, head_branch)

    def _merged(self, head: str) -> str:
        """The merge commit of the shared branch's tip and `head` (or `head` when it is a fast-forward)."""
        tip = git(self.ws, "rev-parse", f"refs/remotes/origin/{self.branch}").decode().strip()
        if git(self.ws, "merge-base", tip, head).decode().strip() == tip:
            return head
        tree = git(self.ws, "merge-tree", "--write-tree", tip, head).decode().split()[0]
        env = _committer()
        message = f"Merge landing {head[:12]} into {self.branch}"
        return git(self.ws, "commit-tree", tree, "-p", tip, "-p", head, "-m", message, env=env).decode().strip()

    def state(self, number: str, head: str) -> str:
        tip = git(self.ws, "rev-parse", f"refs/remotes/origin/{self.branch}").decode().strip()
        done = subprocess.run(["git", "-C", str(self.ws), "merge-base", "--is-ancestor", head, tip], check=False)
        return "merged" if done.returncode == 0 else "open"

    def checks(self, number: str, head: str) -> str:
        try:
            merged = self._merged(head)
        except LandingError:
            return "failure"  # a conflict the merge cannot settle
        with tempfile.TemporaryDirectory(prefix="catalyst-landing-") as tmp:
            work = Path(tmp) / "merged"
            git(self.ws, "worktree", "add", "-q", "--detach", str(work), merged)
            try:
                return "success" if self._check(work) else "failure"
            finally:
                subprocess.run(["git", "-C", str(self.ws), "worktree", "remove", "--force", str(work)], check=False)

    def merge(self, number: str, head: str) -> None:
        merged = self._merged(head)
        git(self.ws, "push", "-q", "origin", f"{merged}:refs/heads/{self.branch}", auth=self.auth)


def catalyst_check(work: Path) -> bool:
    """Whether `catalyst check` passes on a checked-out criterion (the merge result a landing would make)."""
    from catalyst import check
    from catalyst.deployment import load_working_copy

    try:
        return not check.run(load_working_copy(work)).errors
    except Exception:
        return False


class HostForge:
    """A landing's pull requests on a hosted provider (GitHub, GitLab, Forgejo / Gitea; fw-STRUCTURE-000030) with
    the server's token: `contents` and `pull requests` write (on GitHub a GitHub App's installation token is the
    recommended one, decision 33.4). `api` is a self-hosted server's REST root."""

    def __init__(self, kind: str, url: str, branch: str, token: str | None, transport=None, api: str | None = None):
        if not token:
            raise LandingError(f"the {kind} forge needs a token: `serve landing connect --token-command`")
        try:
            self.provider = providers.for_remote(url, kind, token=token, api=api, transport=transport)
        except providers.ProviderError as exc:
            raise LandingError(str(exc)) from exc
        self.branch = branch

    def _do(self, what, *args):
        try:
            return what(*args)
        except providers.ProviderError as exc:
            raise LandingError(str(exc)) from exc

    def open(self, head_branch: str, title: str, body: str) -> Opened:
        return self._do(self.provider.open_pull_request, self.branch, head_branch, title, body)

    def state(self, number: str, head: str) -> str:
        return self._do(self.provider.pull_request_state, number)

    def checks(self, number: str, head: str) -> str:
        return self._do(self.provider.checks, head)

    def merge(self, number: str, head: str) -> None:
        self._do(self.provider.merge, number, head)


def GitHubForge(url: str, branch: str, token: str | None, transport=None, api: str | None = None) -> HostForge:  # noqa: N802
    """The GitHub forge, as earlier versions named it."""
    return HostForge("github", url, branch, token, transport, api)


def _committer() -> dict:
    return {
        "GIT_AUTHOR_NAME": SERVER_NAME,
        "GIT_AUTHOR_EMAIL": SERVER_EMAIL,
        "GIT_COMMITTER_NAME": SERVER_NAME,
        "GIT_COMMITTER_EMAIL": SERVER_EMAIL,
    }


# --- the policy, applied ---------------------------------------------------------------------------------------
@dataclass
class Batch:
    seq: int
    time: str
    signer: str
    roles: list[str]
    message: str
    rows: list[tuple[str, str | None, str | None]]  # (path, before, after)
    via: str = "person"
    change: str = "unlinked"
    types: list[str] = field(default_factory=list)


def _group(rule: dict) -> tuple[str, int]:
    """(kind, minutes) of a rule's `group`."""
    group = rule.get("group")
    if isinstance(group, str):
        kind, spec = group, {}
    else:
        kind, spec = str((group or {}).get("by") or "change"), group or {}
    if kind == "session":
        return kind, int(spec.get("idle_minutes") or 30)
    if kind == "window":
        return kind, int(spec.get("minutes") or 60)
    return "change", 0


def matches(match: dict, b: Batch) -> bool:
    if "via" in match and match["via"] != b.via:
        return False
    if "change" in match and match["change"] != b.change:
        return False
    if "who" in match and not set(match["who"]) & set(b.roles):
        return False
    return not ("types" in match and not set(match["types"]) & set(b.types))


def rule_for(policy: dict, b: Batch) -> dict:
    for rule in policy.get("rules") or []:
        if isinstance(rule, dict) and matches(rule.get("match") or {}, b):
            return rule
    return {"id": "default", **(policy.get("default") or {})}


def _review(rule: dict) -> str:
    review = rule.get("review")
    if not isinstance(review, dict):
        return "none"
    return f"{review.get('approvals', 1)}x {review.get('role')} ({review.get('where', 'catalyst')})"


# --- the lander ------------------------------------------------------------------------------------------------
class Lander:
    """One server's landing: its config from the server's meta, its workspace beside the database."""

    _ticking = threading.Lock()

    def __init__(self, app, forge=None, clock=time.time, transport=None, check=None):
        self.app, self.clock, self.transport, self.check = app, clock, transport, check
        self.url = app.meta("landing.url")
        if not self.url:
            raise LandingError("this server lands nowhere yet: `catalyst serve landing connect <repository>`")
        self.kind = app.meta("landing.forge") or "git"
        self.branch = app.meta("landing.branch") or "criterion"
        self.name = app.meta("landing.name") or "serve-landing"
        self.token_command = app.meta("landing.token_command")
        self.api = app.meta("landing.api") or None
        self.ws = app.db.with_name(app.db.stem + ".landing.git")
        self._forge = forge

    # config
    @staticmethod
    def connect(
        app, url: str, forge: str, token_command: str | None, name: str, branch: str, api: str | None = None
    ) -> dict:
        if forge not in FORGES:
            raise LandingError(f"forge {forge!r}: one of {', '.join(FORGES)}")
        token = read_token(token_command) if token_command else None
        if forge in providers.HOSTED:
            HostForge(forge, url, branch, token, api=api)  # the URL and token are usable
        done = subprocess.run(
            ["git", *_auth(url, token), "ls-remote", "--heads", url, branch],
            capture_output=True,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            check=False,
        )
        if done.returncode != 0:
            raise LandingError(f"{url} cannot be read: {done.stderr.decode('utf-8', 'replace').strip()}")
        if not done.stdout.strip():
            raise LandingError(f"{url} has no branch {branch}")
        for key, value in (("url", url), ("forge", forge), ("branch", branch), ("name", name), ("api", api or "")):
            app.set_meta(f"landing.{key}", value)
        app.set_meta("landing.token_command", token_command or "")
        return {"url": url, "forge": forge, "branch": branch, "credential": name, **({"api": api} if api else {})}

    def token(self) -> str | None:
        return read_token(self.token_command) if self.token_command else None

    def forge(self, token: str | None):
        if self._forge is not None:
            return self._forge
        if self.kind in providers.HOSTED:
            return HostForge(self.kind, self.url, self.branch, token, transport=self.transport, api=self.api)
        return GitForge(self.ws, self.branch, _auth(self.url, token), self.check)

    # the workspace
    def fetch(self, auth: list[str]) -> str:
        if not (self.ws / "HEAD").is_file():
            self.ws.mkdir(parents=True, exist_ok=True)
            git(self.ws, "init", "-q", "--bare")
            git(self.ws, "remote", "add", "origin", self.url)
        git(self.ws, "fetch", "-q", "origin", f"+refs/heads/{self.branch}:refs/remotes/origin/{self.branch}", auth=auth)
        return git(self.ws, "rev-parse", f"refs/remotes/origin/{self.branch}").decode().strip()

    # the tick
    def tick(self) -> dict:
        if not Lander._ticking.acquire(blocking=False):
            return {"busy": True}
        try:
            return self._tick()
        finally:
            Lander._ticking.release()

    def _tick(self) -> dict:
        token = self.token()
        auth = _auth(self.url, token)
        forge = self.forge(token)
        out: dict = {"taken_in": None, "landed": [], "merged": [], "waiting": [], "conflicts": [], "errors": []}
        tip = self.fetch(auth)
        out["taken_in"] = self.take_in(tip)
        policy, problems = self._policy()
        if problems:
            out["errors"] += problems
        else:
            busy = self._in_flight()
            for group in self._groups(policy):
                paths = {path for b in group[1] for path, _, _ in b.rows}
                shared = sorted(p for p in paths if p in busy)
                if shared:  # it was made on top of what is landing: landed after it, never in conflict with it
                    note = f"waits for landing {busy[shared[0]]}, which holds {shared[0]} too"
                    busy.update(dict.fromkeys(paths, busy[shared[0]]))
                    out["waiting"].append(
                        {"id": None, "state": "held", "batches": [b.seq for b in group[1]], "note": note}
                    )
                    continue
                landed = self._land(group, tip, forge, auth)
                if landed["state"] == "open":
                    busy.update(dict.fromkeys(paths, int(landed["id"])))
                out["conflicts" if landed["state"] == "conflict" else "landed"].append(landed)
        for row in self._open():
            followed = self._follow(row, forge)
            if followed["state"] == "merged":
                out["merged"].append(followed)
            elif followed["state"] != "closed":
                out["waiting"].append(followed)
        return out

    def _policy(self) -> tuple[dict, list[str]]:
        from catalyst import landing

        _, dep, corpus = self.app.loaded()
        found = landing.problems(dep, corpus)
        if found:
            return {}, [f"landing policy: {p}" for p in found]
        policy, _ = landing.effective(dep)
        target = policy.get("target") or {}
        named = target.get("credential")
        if named and named != self.name:
            return {}, [f"the landing policy names credential {named!r}; this server's is {self.name!r}"]
        return policy, []

    def _in_flight(self) -> dict[str, int]:
        """{path: landing} of every file an open landing holds."""
        with self.app._conn() as c:
            return dict(
                c.execute(
                    "SELECT ch.path, l.id FROM changes ch JOIN held h ON h.seq = ch.seq "
                    "JOIN landings l ON l.id = h.landing WHERE l.state IN (?, ?, ?, ?) ORDER BY l.id",
                    FOLLOWED,
                ).fetchall()
            )

    # 1. the shared branch, taken in
    def _pending_paths(self, c) -> set[str]:
        rows = c.execute(
            "SELECT ch.path FROM changes ch JOIN held h ON h.seq = ch.seq LEFT JOIN landings l ON l.id = h.landing "
            "WHERE h.landing IS NULL OR (h.landing > 0 AND l.state IN (?, ?, ?, ?, ?))",
            PENDING,
        ).fetchall()
        return {r[0] for r in rows}

    def take_in(self, tip: str) -> int | None:
        """A server batch of what the shared branch holds and the server does not (an admin's push), leaving every
        file a pending landing holds; the batch's number, or None when nothing differs."""
        from catalyst import serve

        theirs = tree_of(self.ws, tip)
        with self.app._write, self.app._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                ours = dict(c.execute("SELECT path, sha FROM files").fetchall())
                if not ours:
                    c.execute("COMMIT")
                    return None  # nothing pushed yet: the first push is the import
                skip = self._pending_paths(c)
                rows = []
                for path in sorted(set(theirs) | set(ours)):
                    mine, git_sha = ours.get(path), theirs[path][1] if path in theirs else None
                    if mine != git_sha and path not in skip:
                        rows.append((path, mine, git_sha))
                if not rows:
                    c.execute("COMMIT")
                    return None
                seq = c.execute("SELECT COALESCE(MAX(seq), 0) FROM batches").fetchone()[0] + 1
                c.execute(
                    "INSERT INTO batches(seq, userid, time, message) VALUES (?, ?, ?, ?)",
                    (seq, "serve-landing", now(), f"the shared branch at {tip[:12]}"),
                )
                for path, before, after in rows:
                    data = git(self.ws, "cat-file", "blob", after) if after else None
                    if after:
                        c.execute("INSERT OR IGNORE INTO blobs(sha, bytes) VALUES (?, ?)", (after, data))
                    c.execute(
                        "INSERT INTO changes(seq, path, before, after) VALUES (?, ?, ?, ?)", (seq, path, before, after)
                    )
                    serve._project(c, seq, path, after, data)
                hold(c, seq, {"name": "the shared branch"}, importing=True)
            except BaseException:
                c.execute("ROLLBACK")
                raise
            c.execute("COMMIT")
        with self.app.changed:
            self.app.changed.notify_all()
        self._together(rows, theirs, skip)
        return seq

    def _together(self, rows: list[tuple], theirs: dict, pending: set[str]) -> None:
        """Open a case for what is wrong only since the shared branch's work (`rows`, just taken in) met the batches
        that wait to land (the files `pending`): neither had it alone (FR-000630)."""

        def there(path: str) -> bytes | None:
            return git(self.ws, "cat-file", "blob", theirs[path][1]) if path in theirs else None

        waiting = {p: there(p) for p in pending if p.endswith(".md")}
        if not waiting:
            return
        with self.app._conn() as c:
            one = (
                "SELECT b.userid FROM held h JOIN batches b ON b.seq = h.seq LEFT JOIN landings l ON l.id = h.landing "
            )
            open_ = "WHERE h.landing IS NULL OR (h.landing > 0 AND l.state IN (?, ?, ?, ?, ?)) ORDER BY h.seq DESC"
            who = c.execute(one + open_, PENDING).fetchone()
        self.app.combined(waiting, self.app._taken_back({p: [b, a] for p, b, a in rows}), who[0] if who else "")

    # 2. held batches, matched and grouped
    def _held(self) -> list[Batch]:
        from catalyst import serve

        with self.app._conn() as c:
            rows = c.execute(
                "SELECT h.seq, b.time, h.signer, h.roles, b.message FROM held h JOIN batches b ON b.seq = h.seq "
                "WHERE h.landing IS NULL ORDER BY h.seq"
            ).fetchall()
            batches = []
            for seq, stamp, signer, roles, message in rows:
                changes = c.execute("SELECT path, before, after FROM changes WHERE seq = ? ORDER BY path", (seq,))
                b = Batch(seq, stamp, signer, json.loads(roles or "[]"), message or "", changes.fetchall())

                def content(sha, c=c):
                    if not sha:
                        return None
                    row = c.execute("SELECT bytes FROM blobs WHERE sha = ?", (sha,)).fetchone()
                    return bytes(row[0]) if row else b""

                entries = []
                ids = []
                for path, before, after in b.rows:
                    if serve.is_journal(path):
                        entries += serve.entries_in(content(before), content(after))
                    elif path.endswith(".md") and (
                        m := ID_FIELD.search((content(after) or content(before) or b"").decode("utf-8", "replace"))
                    ):
                        ids.append((m.group(1), path, after is None))
                self._classify(b, entries, ids)
                batches.append(b)
        return batches

    def _classify(self, b: Batch, entries: list[dict], ids: list[tuple[str, str, bool]]) -> None:
        vias = {str(e.get("via") or "person") for e in entries}
        b.via = "server" if vias == {"server"} else ("agent" if "agent" in vias else "person")
        b.types = sorted({i.split("-")[0] for i, _, _ in ids})
        if b.via == "server":
            b.change = "server"
        elif any(e.get("proposed_by") for e in entries):
            b.change = "proposal-accepted"
        elif self._linked(ids, b.rows):
            b.change = "linked"
        else:
            b.change = "unlinked"

    def _linked(self, ids: list[tuple[str, str, bool]], rows) -> bool:
        from catalyst.edit import is_linked

        if any(path.startswith("rules/") and path.endswith(".md") for path, _, _ in rows):
            return True  # rules are cited
        _, dep, corpus = self.app.loaded()
        for art_id, _, deleted in ids:
            arts = corpus.artifacts.get(art_id)
            if deleted or not arts:
                return True
            if arts[0].prefix in dep.etds and is_linked(dep, corpus, arts[0]):
                return True
        return False

    def _groups(self, policy: dict) -> list[tuple[dict, list[Batch]]]:
        groups: dict[tuple, tuple[dict, list[Batch]]] = {}
        for b in self._held():
            rule = rule_for(policy, b)
            kind, _ = _group(rule)
            key = (rule.get("id"), kind, b.seq if kind == "change" else (b.signer if kind == "session" else ""))
            groups.setdefault(key, (rule, []))[1].append(b)
        ready, clock = [], self.clock()
        for rule, batches in groups.values():
            kind, minutes = _group(rule)
            if kind == "session" and clock - _epoch(batches[-1].time) < minutes * 60:
                continue  # the session may go on
            if kind == "window" and clock - _epoch(batches[0].time) < minutes * 60:
                continue
            ready.append((rule, batches))
        return ready

    # 3. a group, landed
    def _land(self, group: tuple[dict, list[Batch]], tip: str, forge, auth: list[str]) -> dict:
        rule, batches = group
        net: dict[str, list] = {}
        for b in batches:
            for path, before, after in b.rows:
                if path in net:
                    net[path][1] = after
                else:
                    net[path] = [before, after]
        theirs = tree_of(self.ws, tip)
        conflicts = [p for p, (before, after) in net.items() if (theirs.get(p, (None, None))[1]) not in (before, after)]
        stamp = now()
        signers = list(dict.fromkeys(b.signer for b in batches))
        branch = f"landing/{_slug(signers[0])}/{stamp.replace(':', '').replace('-', '')}-{batches[0].seq}"
        with self.app._conn() as c:
            c.execute(
                "INSERT INTO landings(rule, branch, base, state, review, merge, created, updated) "
                "VALUES (?, ?, ?, 'new', ?, ?, ?, ?)",
                (str(rule.get("id")), branch, tip, _review(rule), str(rule.get("merge") or "admin"), stamp, stamp),
            )
            lid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
            c.executemany("UPDATE held SET landing = ? WHERE seq = ?", [(lid, b.seq) for b in batches])
        seqs = [b.seq for b in batches]
        held: list[str] = []
        if conflicts:
            conflicts, held = self._merge(lid, net, theirs, conflicts, signers)
        if conflicts:
            note = "the shared branch changed since these batches: " + ", ".join(sorted(conflicts))
            stop = self._stop(conflicts, net, theirs)
            cases = self._open_cases(lid, sorted(conflicts), net, theirs, signers, stop)
            if stop and not cases:
                self._record_stop(lid, stop)
            note += f" ({', '.join(cases)} opened)" if cases else ""
            self._set(lid, state="conflict", note=note)
            return {"id": lid, "state": "conflict", "batches": seqs, "note": note}
        if all(theirs.get(p, (None, None))[1] == after for p, (_, after) in net.items()):
            self._set(lid, state="merged", head=tip, note="already on the shared branch")
            return {"id": lid, "state": "merged", "batches": seqs, "note": "already on the shared branch"}
        try:
            head = self._commit(lid, batches, net, tip, theirs, signers)
            git(self.ws, "push", "-q", "origin", f"{head}:refs/heads/{branch}", auth=auth)
            title = f"catalyst: {batches[0].message or 'a change'}" + (
                f" (+{len(batches) - 1} more)" if len(batches) > 1 else ""
            )
            opened = forge.open(branch, title[:200], self._body(rule, batches))
        except LandingError as exc:
            self._set(lid, state="failed", note=str(exc))
            return {"id": lid, "state": "failed", "batches": seqs, "note": str(exc)}
        note = f"both sides changed the same part: {', '.join(held)} holds both versions" if held else None
        self._set(lid, state="open", head=head, number=opened.number, url=opened.url, note=note)
        out = {"id": lid, "state": "open", "batches": seqs, "url": opened.url, "rule": rule.get("id")}
        return {**out, "note": note} if note else out

    def _meet(self, dep, net: dict[str, list], theirs: dict, conflicts: list[str]) -> shared_merge.Meeting:
        """What the shared branch and this landing both changed, merged part by part."""
        from catalyst import serve

        def read(sha: str) -> bytes:
            if sha in serve.EMPTY:
                return b""
            data = self.app.blob(sha)
            if data is None and sha in on_branch:
                data = git(self.ws, "cat-file", "blob", sha)
            if data is None:
                raise LookupError(sha)
            return data

        there = {p: sha for p, (_, sha) in theirs.items()}
        on_branch = set(there.values())
        found = {p: (net[p][0], there.get(p), net[p][1]) for p in conflicts}
        shared = {p: (net[p][0], there.get(p)) for p in conflicts}
        for path in [p for p in conflicts if p not in there]:  # gone from the branch: renamed there?
            number = "-".join(Path(path).name.split("-")[:2]) + "-"
            for other, sha in there.items():
                if Path(other).parent == Path(path).parent and Path(other).name.startswith(number):
                    shared.setdefault(other, (None, sha))
        ours = {p: (before, after) for p, (before, after) in net.items()}
        return shared_merge.Meeting(dep, found, shared_merge.follow_renames(ours, shared, found, read), read)

    def _merge(
        self, lid: int, net: dict[str, list], theirs: dict, conflicts: list[str], signers: list[str]
    ) -> tuple[list[str], list[str]]:
        """Merge what both the shared branch and this landing changed: entities and rule documents part by part, the
        indexes and the signers ledger by what each side changed, with the entry that journals it, the server's own.
        A contested part keeps the shared version, and a `RECON-` case of the server's holds both: nobody is there to
        be asked. Returns the conflicts left for a human, and those cases. All or none: a landing with one of those merges nothing."""
        from catalyst import __version__, gates, generated, journal, serve

        actor = self.app.own_actor()
        if actor is None:
            return conflicts, []  # nobody to sign the merge's entry
        _, dep, _ = self.app.loaded()
        met = self._meet(dep, net, theirs, conflicts)
        conflicts = sorted(met.found)
        merged: dict[str, bytes] = {}
        for path in conflicts:
            if path in met.planned:
                merged[path] = met.content(path)
                continue
            if generated.merger(dep, path) not in (generated.merge_index, generated.merge_lines):
                return conflicts, []  # neither generated nor made of parts: a person's to settle
            before, after = net[path]
            sides = [self.app.blob(sha) if sha else None for sha in (before, after)]
            ours = b"" if after in serve.EMPTY else sides[1]
            shared = git(self.ws, "cat-file", "blob", theirs[path][1]) if path in theirs else None
            data = generated.merge(dep, path, sides[0], ours, shared)
            if data is None or (before and sides[0] is None and before not in serve.EMPTY):
                return conflicts, []
            merged[path] = data
        cases = self._contested_cases(lid, met, signers)
        if cases is None:
            return conflicts, []  # a part to settle that no case can hold
        met.answers = {q.code: shared_merge.DISPUTED for q in met.asked}
        stamp, name = now(), str(actor["name"])
        files = []
        blobs = {}
        versions = merge_record.versions({p: met.found[p] for p in merged})
        for path in met.names - set(met.planned):
            net[path] = [theirs.get(path, (None, None))[1], None]
        for path, data in merged.items():
            held = theirs.get(path, (None, None))[1]
            sha = serve.blob_sha(data, len(held) if held else 40)
            net[path] = [net.get(path, [None])[0], sha]
            blobs[sha] = data
            files.append({"path": serve.WC + path, "before": held, "after": sha})
        entry = {
            "timestamp": stamp,
            "actor": name,
            "command": "catalyst serve landing",
            "action": "update",
            "artifact": f"landing {lid}",
            "targets": [],
            "intent": [
                "Files the shared branch and these batches both changed: entities and rules merged part by part, "
                "indexes and the signers ledger by what each side changed"
            ],
            "files": files,
            "writer": f"catalyst/{__version__}",
            "tier": "chore",
            "via": "server",
            **(gates.merged_authors(dep, {serve.WC + p: [b for b in met.found[p][1:] if b] for p in merged}) or {}),
            **({"versions": versions} if versions else {}),
            **met.record(cases),
        }
        blobs |= self._shared_blobs(versions)
        # a shard of this landing's own: no other landing, and nothing the server holds, ever appends to it
        shard = f"{journal.SHARDS}/{journal.actor_slug(name)}@serve-landing-{lid}/{stamp[:7]}.jsonl"
        data = (json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8")
        sha = serve.blob_sha(data, 40)
        blobs[sha] = data
        net[shard] = [None, sha]
        with self.app._conn() as c:
            c.executemany("INSERT OR IGNORE INTO blobs(sha, bytes) VALUES (?, ?)", list(blobs.items()))
        return [], sorted(set(cases.values()))

    def _contested_cases(self, lid: int, met: shared_merge.Meeting, signers: list[str]) -> dict[str, str] | None:
        """The case holding both versions of each file with a contested part, by path: opened in a batch of the
        server's own, or the open one that names the document already. None when one cannot be written."""
        from catalyst import serve
        from catalyst.edit import EditError
        from catalyst.ids import IdError
        from catalyst.proposals import ProposalError

        asked: dict[str, list[shared_merge.Question]] = {}
        for q in met.asked:
            asked.setdefault(q.path, []).append(q)
        actor = self.app.own_actor()
        if asked and (actor is None or not actor.get("userid")):
            return None
        cases = {}
        for path, contested in asked.items():
            try:
                _, dep, corpus = self.app.loaded()
                case, files, new = shared_merge.dispute(
                    dep,
                    corpus,
                    path,
                    met.found,
                    contested,
                    actor or {},
                    ", ".join(signers),
                    f"which landing {lid} merged",
                )
                if files:
                    self.app.own_batch(
                        lambda _held, files=files: {p: text.encode("utf-8") for p, text in files.items()},
                        command="catalyst serve landing",
                        action="create" if new else "update",
                        artifact=case,
                        intent=f"Hold both versions of what landing {lid} could not merge",
                    )
            except (serve.ServeError, ProposalError, EditError, IdError, KeyError, OSError) as exc:
                print(f"catalyst serve: no case for landing {lid}: {exc}", file=sys.stderr)
                return None
            cases[path] = case
        return cases

    def _shared_blobs(self, versions: dict[str, dict[str, str | None]]) -> dict[str, bytes]:
        """The shared branch's versions among `versions`: the server takes the branch in only between landings."""
        return {sha: git(self.ws, "cat-file", "blob", sha) for v in versions.values() if (sha := v["shared"])}

    def _stop(self, paths: list[str], net: dict[str, list], theirs: dict) -> dict:
        """What the entry of a landing stopped on `paths` records (REQ-000145), its versions kept here; empty when
        nobody signs, when no version is known, or when these very versions are recorded already."""
        held = merge_record.versions({p: (net[p][0], theirs.get(p, (None, None))[1], net[p][1]) for p in paths})
        if not held or self.app.own_actor() is None or merge_record.known(self.app.loaded()[1], held):
            return {}
        blobs = self._shared_blobs(held)
        with self.app._conn() as c:
            c.executemany("INSERT OR IGNORE INTO blobs(sha, bytes) VALUES (?, ?)", list(blobs.items()))
        return merge_record.stopped(paths, held)

    def _record_stop(self, lid: int, stop: dict) -> None:
        """Journal a landing that stopped and opened no case, in a batch of the server's own. One that cannot be
        recorded never hides the conflict."""
        from catalyst import serve

        try:
            self.app.own_batch(
                lambda _held: {},
                command="catalyst serve landing",
                action=merge_record.CONFLICT,
                artifact=f"landing {lid} stopped",
                intent=merge_record.INTENT,
                extra=stop,
            )
        except (serve.ServeError, OSError) as exc:
            print(f"catalyst serve: landing {lid}'s conflict not recorded: {exc}", file=sys.stderr)

    def _open_cases(
        self, lid: int, paths: list[str], net: dict, theirs: dict, signers: list[str], stop: dict
    ) -> list[str]:
        """Open a `RECON-` case for each document a person wrote that conflicts, in a batch of the server's own, and
        return their IDs; the first one's entry records the `stop`. None without an identity to sign it, for a file on one side only, or when an open case
        names the document already. A case that cannot be opened never hides the conflict."""
        from catalyst import generated, proposals, serve
        from catalyst.edit import EditError
        from catalyst.ids import IdError

        actor = self.app.own_actor()
        if actor is None or not actor.get("userid"):
            return []
        opened = []
        for path in paths:
            shared, waiting = theirs.get(path, (None, None))[1], net[path][1]
            if not path.endswith(".md") or not shared or not waiting:
                continue
            try:
                _, dep, corpus = self.app.loaded()
                if generated.merger(dep, path) is generated.merge_index:
                    continue  # it follows its entities: settled with them
                why = (
                    f"Landing {lid} stopped: `{path}` changed on the shared branch and in the batches of "
                    f"{', '.join(signers)}. Nothing was merged. Settle the file on the shared branch, then run "
                    f"`catalyst serve landing retry {lid}`."
                )
                case = proposals.conflict_case(dep, corpus, path, (shared, waiting), actor, ", ".join(signers), why)
                if case is None:
                    continue
                case_id, files = case
                self.app.own_batch(
                    lambda _held, files=files: {p: text.encode("utf-8") for p, text in files.items()},
                    command="catalyst serve landing",
                    action="create",
                    artifact=case_id,
                    intent=f"Open a case for the conflict that stopped landing {lid}",
                    extra=None if opened else stop,
                )
                opened.append(case_id)
            except (serve.ServeError, proposals.ProposalError, EditError, IdError, KeyError, OSError) as exc:
                print(f"catalyst serve: no case opened for landing {lid}: {exc}", file=sys.stderr)
        return opened

    def _commit(self, lid: int, batches: list[Batch], net: dict, tip: str, theirs: dict, signers: list[str]) -> str:
        index = self.ws / f"landing-{lid}.index"
        env = {**_committer(), "GIT_INDEX_FILE": str(index)}
        try:
            git(self.ws, "read-tree", tip, env=env)
            with self.app._conn() as c:
                for path, (_, after) in sorted(net.items()):
                    if after is None:
                        # mode 0 removes it; `--force-remove` refuses to run in a bare repository
                        gone = f"0 {'0' * len(tip)}\t{path}\0".encode()
                        git(self.ws, "update-index", "-z", "--index-info", input=gone, env=env)
                        continue
                    row = c.execute("SELECT bytes FROM blobs WHERE sha = ?", (after,)).fetchone()
                    data = bytes(row[0]) if row else b""
                    sha = git(self.ws, "hash-object", "-w", "--stdin", input=data).decode().strip()
                    mode = theirs.get(path, ("100644", ""))[0]
                    git(self.ws, "update-index", "--add", "--cacheinfo", f"{mode},{sha},{path}", env=env)
            tree = git(self.ws, "write-tree", env=env).decode().strip()
        finally:
            index.unlink(missing_ok=True)
        lines = [f"catalyst: landing {lid} ({len(batches)} batch(es) from catalyst serve)", ""]
        lines += [f"- batch {b.seq} by {b.signer} ({b.via}, {b.change}): {b.message}" for b in batches]
        lines += ["", *[f"Signed-off-by: {s}" for s in signers]]
        message = "\n".join(lines) + "\n"
        return git(self.ws, "commit-tree", tree, "-p", tip, input=message.encode(), env=_committer()).decode().strip()

    @staticmethod
    def _body(rule: dict, batches: list[Batch]) -> str:
        lines = [
            f"Landed by `catalyst serve` under the landing rule `{rule.get('id')}` "
            f"(review: {_review(rule)}; merge: {rule.get('merge')}).",
            "",
        ]
        lines += [f"- batch {b.seq} by {b.signer} ({b.via}, {b.change}): {b.message}" for b in batches]
        return "\n".join(lines)

    # 4. open landings, followed
    def _open(self) -> list[dict]:
        with self.app._conn() as c:
            c.row_factory = _rows
            return c.execute("SELECT * FROM landings WHERE state IN (?, ?, ?, ?) ORDER BY id", FOLLOWED).fetchall()

    def _follow(self, row: dict, forge) -> dict:
        out = {"id": row["id"], "url": row["url"], "rule": row["rule"]}
        try:
            state = forge.state(row["number"], row["head"])
            if state in ("merged", "closed"):
                self._set(row["id"], state=state)
                return {**out, "state": state}
            if row["review"] != "none":
                self._set(row["id"], state="waiting-review")
                return {**out, "state": "waiting-review"}
            if row["merge"] != "auto":
                self._set(row["id"], state="waiting-admin")
                return {**out, "state": "waiting-admin"}
            checks = forge.checks(row["number"], row["head"])
            if checks == "failure":
                self._set(row["id"], state="check-failed", note="the catalyst check failed: a human decides")
                return {**out, "state": "check-failed"}
            if checks != "success":
                return {**out, "state": row["state"]}
            forge.merge(row["number"], row["head"])
        except LandingError as exc:
            self._set(row["id"], note=str(exc))
            return {**out, "state": row["state"], "note": str(exc)}
        self._set(row["id"], state="merged")
        return {**out, "state": "merged"}

    def _set(
        self,
        lid: int,
        state: str | None = None,
        head: str | None = None,
        number: str | None = None,
        url: str | None = None,
        note: str | None = None,
    ) -> None:
        with self.app._conn() as c:
            c.execute(
                "UPDATE landings SET state = COALESCE(?, state), head = COALESCE(?, head), number = COALESCE(?, number), "
                "url = COALESCE(?, url), note = COALESCE(?, note), updated = ? WHERE id = ?",
                (state, head, number, url, note, now(), lid),
            )

    # the host's view
    def list(self) -> list[dict]:
        with self.app._conn() as c:
            c.row_factory = _rows
            rows = c.execute("SELECT * FROM landings ORDER BY id").fetchall()
            for row in rows:
                row["batches"] = [s for (s,) in c.execute("SELECT seq FROM held WHERE landing = ?", (row["id"],))]
            held = [s for (s,) in c.execute("SELECT seq FROM held WHERE landing IS NULL ORDER BY seq")]
        return [*rows, *([{"id": None, "state": "held", "batches": held}] if held else [])]

    def retry(self, lid: int) -> list[int]:
        """Hold a conflicted (or failed) landing's batches again, once a human settled the shared branch."""
        with self.app._conn() as c:
            row = c.execute("SELECT state FROM landings WHERE id = ?", (lid,)).fetchone()
            if row is None:
                raise LandingError(f"no landing {lid}")
            if row[0] not in ("conflict", "failed", "check-failed", "closed"):
                raise LandingError(f"landing {lid} is {row[0]}: only a conflicted, failed or closed one is retried")
            seqs = [s for (s,) in c.execute("SELECT seq FROM held WHERE landing = ?", (lid,))]
            c.execute("UPDATE held SET landing = NULL WHERE landing = ?", (lid,))
            c.execute("UPDATE landings SET state = 'retried', updated = ? WHERE id = ?", (now(), lid))
        return seqs


def _rows(cursor, row) -> dict:
    return {d[0]: v for d, v in zip(cursor.description, row, strict=True)}


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-") or "someone"


def read_token(command: str, windows: bool | None = None) -> str:
    """The token `command` prints; the command split by this platform's rules (BUG-000062: a Windows path keeps its
    backslashes)."""
    from catalyst.identity.provider import split_command

    try:
        argv = split_command(command, windows=windows)
    except ValueError:
        raise LandingError("the token command cannot be split into a program and its arguments") from None
    if not argv:
        raise LandingError("the token command is empty")
    try:
        done = subprocess.run(argv, capture_output=True, text=True, check=False)
    except OSError as exc:
        raise LandingError(f"the token command cannot be run ({type(exc).__name__})") from None
    token = done.stdout.strip()
    if done.returncode != 0 or not token:
        raise LandingError(f"the token command failed: {done.stderr.strip() or 'it printed nothing'}")
    return token


def start(app, every: float = 60.0) -> threading.Thread | None:
    """While the server runs, a tick every minute, once it is connected (`serve landing connect`)."""
    if not app.meta("landing.url"):
        return None

    def loop() -> None:
        while True:
            try:
                result = Lander(app).tick()
                for err in result.get("errors") or []:
                    print(f"catalyst serve: landing: {err}", file=sys.stderr)
            except Exception as exc:  # never the server's end: said, and tried again
                print(f"catalyst serve: landing could not run: {exc}", file=sys.stderr)
            time.sleep(every)

    thread = threading.Thread(target=loop, name="landing", daemon=True)
    thread.start()
    return thread
