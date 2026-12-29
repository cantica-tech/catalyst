"""`catalyst serve` and its share driver (roadmap R3.9).

The server is a remote that understands catalyst. It keeps every version of
a criterion's files as git blobs and takes pushes one batch at a time; each
person's criterion stays in catalyst's home and works offline
(`what-is-going-on/19-server-design.md`, decisions of 2026-10-10).

Server side (`Server`, SQLite from the standard library):

- the truth is `batches` (who pushed, when), `changes` (each file's
  `before` and `after` in a batch) and `blobs` (every version, by its git
  hash, checked on arrival); `files` (each path's current version) and
  `ids` (which file holds which artifact ID) are derived, and `rebuild`
  recomputes them;
- a push is applied all or nothing. It is refused, with nothing applied,
  when a file moved on the server since the client's version (409), when a
  journal shard is not appended to, when a change to a file the server
  already has is not journaled, when a new entry names a signer other than
  the token's user, when an artifact ID is already another file's, or when
  a `RECON-` case changes beyond the signer's `reconciliation` level;
- the first push is an import: it brings the whole history, signed by
  whoever made it, so only its signers are not checked;
- every request carries a bearer token; the server stores only its hash.
  Tokens are issued and revoked on the server's host (`catalyst serve
  token`).

Client side (`ServeShare`, the `serve` share driver): `catalyst.toml` has
`share = "serve"` and `share_url = "<url>"`; the token is in
`$CATALYST_HOME/credentials` (`catalyst share login`), never in a criterion
or a project. The client remembers the server's state it last saw (batch
number, each file's version) in the criterion's git directory: a file that
differs from it is a local change, and a pull that would overwrite one
stops with no file changed.

JSON over HTTP, `/v1`: `GET head`, `GET changes?since=<batch>`,
`GET blobs/<sha>`, `POST have` (which blobs the server lacks), `POST push`.
The read side (R3.9 S3) answers what the CLI's read commands
answer, with their own code over the server's current files:
`GET list?type=&filter=`, `GET view/<id>`, `GET backlog`,
`GET journal?since=&artifact=&actor=&rule=`, `GET graph` (header
`X-Catalyst-Batch`: the batch the answer is for), and `GET events`, a
server-sent event stream of batch numbers.

Local mode (`catalyst serve --local`, `LocalReader`): the same read
endpoints over one project's own criterion, read-only, on loopback, with a
token made for the run; `GET check` returns `catalyst check --json`. A
client reads every criterion the same way, served or not.
"""

from __future__ import annotations

import base64
import contextlib
import datetime
import hashlib
import http.server
import json
import os
import re
import secrets
import socketserver
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from catalyst import by_hand, merge_record, shared_merge

if TYPE_CHECKING:
    from catalyst.corpus import Corpus
    from catalyst.deployment import Deployment
    from catalyst.merge_table import Ruling

API = "/v1"
WC = ".criterion/"
LEVELS = {"none": 0, "propose": 1, "full": 2}
USERS = "IAM/users/users.json"
RETIRED_USERS = "IAM/users/users.retired.json"
POINTER = "IAM/identity.json"  # the criterion's pointer to catalyst-users (fw-IDENTITY-000007)
SIGNERS = "IAM/signers.jsonl"  # the signers ledger of a deployment with an identity provider (fw-IDENTITY-000003)
ROLES = "IAM/roles/roles.json"
MAX_BODY = 512 * 1024 * 1024
ID_FIELD = re.compile(r"^\| \*\*ID\*\* \| `([^`]+)` \|", re.M)
STATUS_FIELD = re.compile(r"^\| \*\*Status\*\* \| ([^|]+?) \|", re.M)
TRIGGER_FIELD = re.compile(r"^\| \*\*Trigger\*\* \| ([^|]+?) \|", re.M)
RECON_INDEX = "reconciliations/reconciliations.md"
RECON_CASE = re.compile(r"reconciliations/RECON-[^/]+\.md$")
SIGNER_FIELD = re.compile(r"^\| \*\*Signed-off-by\*\* \| ([^|]+?) \|", re.M)

SCHEMA = """
CREATE TABLE IF NOT EXISTS batches(seq INTEGER PRIMARY KEY, userid TEXT NOT NULL, time TEXT NOT NULL, message TEXT);
CREATE TABLE IF NOT EXISTS changes(seq INTEGER NOT NULL, path TEXT NOT NULL, before TEXT, after TEXT,
                                   PRIMARY KEY (seq, path));
CREATE TABLE IF NOT EXISTS blobs(sha TEXT PRIMARY KEY, bytes BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, sha TEXT NOT NULL, seq INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS ids(id TEXT PRIMARY KEY, path TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tokens(id INTEGER PRIMARY KEY, hash TEXT UNIQUE NOT NULL, userid TEXT NOT NULL,
                                  created TEXT NOT NULL, revoked TEXT);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class ServeError(Exception):
    """A refusal, with the HTTP status that carries it and its details."""

    def __init__(self, status: int, message: str, **details):
        super().__init__(message)
        self.status, self.details = status, details

    def payload(self) -> dict:
        return {"error": str(self), **self.details}


def now() -> str:
    return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def blob_sha(data: bytes, length: int = 40) -> str:
    """A git blob's object id (SHA-1, or SHA-256 for a 64-hex id)."""
    h = hashlib.sha256() if length == 64 else hashlib.sha1(usedforsecurity=False)  # git's object id
    h.update(b"blob %d\0" % len(data))
    h.update(data)
    return h.hexdigest()


EMPTY = {blob_sha(b""), blob_sha(b"", 64)}  # an empty file: known everywhere, stored nowhere


def safe_path(path: object) -> str:
    """A criterion-relative path, refused when it could leave the criterion."""
    p = str(path)
    parts = p.split("/")
    if not p or p.startswith("/") or "\\" in p or "\0" in p or ".." in parts or parts[0] in (".git", ""):
        raise ServeError(422, f"'{p}' is not a criterion-relative path")
    return p


def is_journal(path: str) -> bool:
    """The legacy journal file or a shard, live or zipped (`<shard>.jsonl.zip`, fw-STRUCTURE-000040)."""
    return path == "development/journal.jsonl" or (
        path.startswith("development/journal/") and path.endswith((".jsonl", ".jsonl.zip"))
    )


def shard_bytes(path: str, data: bytes | None) -> bytes | None:
    """A journal file's lines as bytes: a zipped shard's unzipped (a malformed archive is a 422), any other as is."""
    if data is None or not path.endswith(".zip"):
        return data
    from catalyst import rotation

    try:
        return rotation.unzip_text(data).encode("utf-8")
    except Exception:
        raise ServeError(422, f"{path} is not a zipped journal shard") from None


def journal_changes(
    rows: list[tuple[str, str | None, str | None]], blob
) -> list[tuple[str, bytes | None, bytes | None]]:
    """Each journal change of a push as (path, the shard's lines before, after), for `entries_in`.

    A rotation (fw-STRUCTURE-000040) removes `<shard>.jsonl` and adds `<shard>.jsonl.zip` in one push: the removal
    is no change of its own, and the archive is read as the shard it replaces, so it may only add lines to it. An
    archive removed, or a shard removed without its archive, is refused by `entries_in` like any shortened shard."""
    by_path = {p: (before, after) for p, before, after in rows}
    out = []
    for p, before, after in rows:
        if not is_journal(p):
            continue
        if p.endswith(".jsonl") and after is None and (by_path.get(p + ".zip") or (None, None))[1] is not None:
            continue  # rotated: the archive's row carries the shard's lines
        old = shard_bytes(p, blob(before))
        if p.endswith(".zip") and before is None and p.removesuffix(".zip") in by_path:
            old = blob(by_path[p.removesuffix(".zip")][0])
        out.append((p, old, shard_bytes(p, blob(after))))
    return out


def slug(value: object) -> str:
    return re.sub(r"[^a-z0-9._-]+", "-", str(value or "").strip().lower()).strip("-.")


def _own_open_proposal(user: dict, case: bytes | None) -> bool:
    """Whether the reconciliation case `case` is a proposal still open that `user` made: its author may withdraw it
    (rr-META-016)."""
    from catalyst.edit import _same_user
    from catalyst.proposals import OPEN, TRIGGER

    return (
        field_of(STATUS_FIELD, case) in OPEN
        and (field_of(TRIGGER_FIELD, case) or "").strip("`") == TRIGGER
        and _same_user(user, field_of(SIGNER_FIELD, case) or "")
    )


def field_of(pattern: re.Pattern, data: bytes | None) -> str | None:
    if data is None:
        return None
    found = pattern.search(data.decode("utf-8", "replace"))
    return found.group(1).strip() if found else None


def entries_in(old: bytes | None, new: bytes | None) -> list[dict]:
    """The entries a push appends to a journal shard (ServeError when it
    does anything but append)."""
    old = old or b""
    if new is None or not new.startswith(old):
        raise ServeError(422, "a journal shard is append-only: a push may only add lines to it")
    out = []
    for line in new[len(old) :].decode("utf-8").splitlines():
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            raise ServeError(422, "a pushed journal line is not JSON") from None
        if not isinstance(entry, dict):
            raise ServeError(422, "a pushed journal line is not an entry")
        out.append(entry)
    return out


def entry_shas(entry: dict) -> list[tuple[str, str]]:
    """(criterion path, blob) for every criterion version an entry names."""
    out = []
    for f in entry.get("files") or []:
        if isinstance(f, dict) and str(f.get("path", "")).startswith(WC):
            for key in ("before", "after"):
                if f.get(key):
                    out.append((str(f["path"])[len(WC) :], str(f[key])))
    return out


def _or_none(content: Callable[[str | None], bytes | None], sha: str) -> bytes | None:
    """A blob the server or the push holds, else None."""
    try:
        return content(sha)
    except ServeError:
        return None


@dataclass
class _Table:
    """The merge table in force, for the signer of a push who is no admin."""

    dep: Deployment
    corpus: Corpus
    held: set[str]
    fetch: Callable[[str], bytes | None]

    def by_right(self, entry: dict) -> bool:
        """Whether their roles give them the change `entry` records, so that it needs no command's grant."""
        if not entry.get("decided_as"):
            return False
        case = self.corpus.artifacts.get(str(entry.get("artifact")))
        if case and case[0].prefix == "RECON":
            said = self.case(case[0].file.read_bytes())
            return said is not None and bool(said.decided) and not (said.written or said.barred or said.free)
        return by_hand.by_right(self.dep, self.held, entry, self.fetch)

    def case(self, text: bytes | None) -> Ruling | None:
        """What the table says of the proposal a case holds; None for another case, or one it cannot read."""
        from catalyst import proposals

        case = by_hand.text_of(text or b"")
        value = lambda name: proposals._field_of(case, name)  # noqa: E731
        if value("Trigger") != proposals.TRIGGER:
            return None
        base, offered = (proposals._blob_in(value(n)) for n in ("Baseline", "Proposed"))
        texts = [self.fetch(sha) if sha else None for sha in (base, offered)]
        if texts[0] is None or texts[1] is None:
            return None
        found = self.corpus.artifacts.get(value("Entity"))
        was, now = (by_hand.text_of(t or b"") for t in texts)
        return proposals.rule_on_texts(self.dep, self.held, found[0].prefix if found else None, was, [now])


# --- the server -------------------------------------------------------------
class Reads:
    """The read side, over whatever `loaded()` gives: the CLI's own views."""

    static: Path | None = None  # a directory of files served beside the API (`serve --local --static`)

    def admit(self, who: str | dict) -> None:
        """Whether this server lets `who` in beyond its token (design 32): a shared server with a membership
        ledger fails closed; every other reader admits whoever holds a valid token."""
        return None

    def members_call(self, who: str | dict, token: str, method: str, body: dict) -> dict:
        raise ServeError(409, "no membership ledger is open on this server (`catalyst serve members open`)")

    def loaded(self) -> tuple:  # (batch, deployment, corpus)
        raise NotImplementedError

    def check(self) -> dict:
        raise ServeError(501, "check runs where the criterion's git history is: `catalyst serve --local`, or the CLI")

    def modules(self, path: str, query: dict[str, list[str]]) -> object:
        raise ServeError(501, "modules are this machine's: `catalyst serve --local`, or `catalyst module`")

    def share(self, query: dict[str, list[str]]) -> object:
        raise ServeError(
            501, "the share status is this machine's: `catalyst serve --local`, or `catalyst share status`"
        )

    def read(self, what: str, query: dict[str, list[str]], item: str = "") -> tuple[int, object]:
        """(batch, what `catalyst <what> --json` prints) for list, view,
        backlog, journal, graph, inbox, history, impact, approvals, analyses, definitions, and the commands
        and their specs (`catalyst spec --json`)."""
        from catalyst import views
        from catalyst.journal import JournalError
        from catalyst.spec import SpecError

        seq, dep, corpus = self.loaded()
        one = lambda key: (query.get(key) or [None])[0]  # noqa: E731
        try:
            if what == "list":
                data = views.list_items(
                    dep, corpus, one("type") or "all", views.parse_filters(query.get("filter")), one("template_type")
                )
            elif what == "view":
                data = views.view(dep, corpus, item)
            elif what == "graph":
                data = views.graph(dep, corpus)
            elif what == "inbox":
                from catalyst import inbox

                data = inbox.inbox(dep, corpus)
            elif what == "history":
                from catalyst import history

                # a served criterion has no git of its own: its blobs are the server's
                held = getattr(self, "blob", None)
                has_git = (dep.root / ".git").exists()
                data = history.history(dep, corpus, item, None if has_git or held is None else held)
            elif what == "impact":
                from catalyst import impact

                depth = one("depth")
                data = impact.impact(dep, corpus, item, one("direction") or "both", int(depth) if depth else None)
            elif what == "approvals":
                from catalyst import gates

                try:
                    data = gates.report(dep, corpus, item)
                except gates.GateError as e:
                    raise ServeError(404, str(e)) from None
            elif what == "analyses":
                from catalyst import analysis

                try:
                    if item:
                        data = analysis.report(analysis.context(dep, item, corpus))
                    else:
                        data = {"analyses": analysis.summaries(dep, corpus)}
                except analysis.AnalysisError as e:
                    raise ServeError(404, str(e)) from None
            elif what == "definitions":
                data = {"definitions": views.definitions(dep)}
            elif what == "backlog":
                data = views.backlog(dep, corpus)
            elif what == "commands":
                from catalyst import spec

                try:
                    data = {"commands": spec.catalogue(spec.load_section4(dep))}
                except SpecError:
                    data = {"commands": []}  # no §4 to read: no command to list
            elif what == "spec":
                from catalyst import spec

                command, _, part = item.partition("/")
                data = {
                    "command": command.lstrip("/"),
                    "part": part or None,
                    "text": spec.spec(dep, command, part or None),
                }
            else:
                data = views.journal_entries(dep, one("since"), one("artifact"), one("actor"), one("rule"))
        except views.ViewError as e:
            raise ServeError(404, str(e)) from None
        except SpecError as e:
            raise ServeError(404, str(e)) from None
        except JournalError as e:
            raise ServeError(400, str(e)) from None
        return seq, data


class ProviderTokens:
    """An identity provider's access tokens, accepted by introspection (fw-IDENTITY-000005): only when the
    provider says the token is active, issued by this issuer and meant for the server's API client. A
    result is kept at most 30 seconds and never past the token's expiry, keyed by the token's hash."""

    TTL = 30.0
    SIZE = 10_000

    def __init__(self, issuer: str, api_client_id: str, api_client_secret: str, transport=None, clock=time.time):
        from catalyst.identity.http import Http
        from catalyst.identity.oidc import OIDCClient
        from catalyst.provider import ProviderSettings

        conf = ProviderSettings(
            issuer=issuer.rstrip("/"), api_client_id=api_client_id, api_client_secret=api_client_secret
        )
        self.issuer = conf.issuer
        self.oidc = OIDCClient(conf, Http(transport, timeout=conf.timeout), clock=clock)  # type: ignore[arg-type]
        self.clock = clock
        self._cache: dict[str, tuple[float, dict]] = {}
        self._lock = threading.Lock()

    def claims(self, token: str) -> dict | None:
        from catalyst.identity.errors import CatalystUsersError

        key, now = _hash(token), self.clock()
        with self._lock:
            hit = self._cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
        try:
            found = self.oidc.introspect(token)
        except CatalystUsersError:
            raise ServeError(503, "the identity provider cannot be reached") from None
        if not self.oidc.accepts(found):
            return None
        with self._lock:
            if len(self._cache) >= self.SIZE:
                self._cache.clear()
            self._cache[key] = (min(now + self.TTL, float(found["exp"])), found)
        return found


class Server(Reads):
    def __init__(
        self,
        db: Path,
        provider_tokens: ProviderTokens | None = None,
        criterion: str | None = None,
        backend: object = None,
        master: bytes | None = None,
        members: bool = True,
    ):
        """`members=False`: the host's own commands, which open no admission (recovering a key the server cannot
        read yet, for one)."""
        self.provider_tokens = provider_tokens
        self.db = Path(db)
        self.db.parent.mkdir(parents=True, exist_ok=True)
        self._write = threading.Lock()
        self._loading = threading.Lock()
        self._loaded: tuple | None = None  # (batch, deployment, corpus) the reads answer from
        self.changed = threading.Condition()  # notified when a batch lands (the events stream)
        from catalyst import serve_landing

        with self._conn() as c:
            c.executescript(SCHEMA + serve_landing.TABLES)
        self.criterion = self._criterion(criterion)
        self.admission = None  # design 32: set when a membership ledger is open
        from catalyst import membership

        if members and membership.Ledger.is_open(self._conn):
            self.open_membership(backend, master)

    # --- membership (design 32, fw-IDENTITY-000012) ----------------------------------------------------------
    def open_membership(self, backend: object = None, master: bytes | None = None) -> None:
        """Admit by the membership ledger from now on: its master key read (the keychain or a key-management
        service), the provider reached through the system account. A ledger the server cannot read stops it."""
        from catalyst import membership

        if self.criterion is None:
            raise ServeError(409, "a membership ledger serves one criterion: start the server with --criterion NAME")
        try:
            if master is None:
                command = membership.env_key_command() or self.meta("members.key_command")
                if not command:
                    raise membership.MembershipError("no master key is recorded: `catalyst serve key init`", 409)
                master = membership.read_master(command)
            if backend is None:
                backend = self._system_backend()
            ledger = membership.Ledger(self._conn, master)
            ledger.members()  # the whole chain verifies, or the server does not start
        except membership.MembershipError as exc:
            raise ServeError(exc.status, str(exc)) from None
        self.admission = membership.Admission(ledger, self.criterion, backend)

    def _system_backend(self) -> object:
        from catalyst import provider

        issuer = self.meta("members.issuer") or (self.provider_tokens.issuer if self.provider_tokens else None)
        backend = provider.system_backend(issuer) if issuer else None
        if backend is None:
            raise ServeError(
                503,
                "membership needs this host's catalyst-users system account for the criterion's provider "
                "(`catalyst-users setup`)",
            )
        return backend

    def meta(self, key: str) -> str | None:
        with self._conn() as c:
            row = c.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, value))

    def admit(self, who: str | dict) -> None:
        if self.admission is None:
            return
        from catalyst import membership

        if not isinstance(who, dict):
            raise ServeError(403, "this server admits only the identity provider's tokens: its membership is recorded")
        try:
            self.admission.admit(membership.username_of(who), membership.is_admin(who, self.criterion))
        except membership.MembershipError as exc:
            raise ServeError(exc.status, str(exc)) from None

    def members_call(self, who: str | dict, token: str, method: str, body: dict) -> dict:
        """`GET /members` lists the ledger's members; `POST /members` adds, removes or adopts one, at the provider
        and in the ledger. The Admin and the criterion's admins only."""
        from catalyst import membership

        if self.admission is None:
            return super().members_call(who, token, method, body)
        if not isinstance(who, dict) or not membership.is_admin(who, self.criterion):
            raise ServeError(403, f"only the Admin and {self.criterion}'s admins manage its members")
        ledger, backend = self.admission.ledger, self.admission.backend
        try:
            if method == "GET":
                return {"criterion": self.criterion, "members": sorted(ledger.members())}
            op, member = str(body.get("op") or ""), str(body.get("member") or "").strip()
            if op not in ("add", "remove", "adopt") or not member:
                raise ServeError(422, "a members change is {op: add|remove|adopt, member, reason}")
            entry = membership.record(
                op, membership.username_of(who), str(body.get("reason") or ""), token, member=member
            )
            current = ledger.members()
            if op in ("add", "adopt") and member in current:
                raise ServeError(409, f"{member} is already a member of {self.criterion}")
            if op == "remove" and member not in current:
                raise ServeError(404, f"{member} is not a member of {self.criterion}")
            try:
                if op == "add":
                    backend.add_member(self.criterion, member, system=True)
                elif op == "remove":
                    backend.remove_member(self.criterion, member, system=True)
                elif not backend.is_member(self.criterion, member, system=True):
                    raise ServeError(422, f"{member} is not a member at the identity provider: add them instead")
            except ServeError:
                raise
            except Exception as exc:  # the provider's refusal (a person outside the realm), never a secret
                raise ServeError(422, f"the identity provider refused: {exc}") from None
            written = ledger.append(entry)
            self.admission.forget(member)
            return {"criterion": self.criterion, "op": op, "member": member, "seq": written["seq"]}
        except membership.MembershipError as exc:
            raise ServeError(exc.status, str(exc)) from None

    def fingerprint(self, intent: str = "the membership ledger's daily fingerprint (design 32)") -> dict:
        """Write the ledgers' heads into the criterion: one line of `IAM/membership.fingerprints.jsonl`, journaled
        by the server's own batch, signed by the identity that opened the ledger."""
        from catalyst import membership

        if self.admission is None:
            raise ServeError(409, "no membership ledger is open on this server")
        ledger = self.admission.ledger
        heads = {k: h for k in membership.KINDS if (h := ledger.head(k))}
        seq = self.own_batch(
            lambda held: {membership.FINGERPRINTS: held(membership.FINGERPRINTS) + membership.fingerprint_line(heads)},
            command="catalyst serve members",
            action="sync",
            artifact="membership",
            intent=intent,
        )
        return {"seq": seq, "heads": heads}

    def own_actor(self) -> dict | None:
        """Who signs what the server writes itself: the identity that opened its membership ledger, or None."""
        actor = json.loads(self.meta("members.actor") or "{}")
        return actor if actor.get("name") else None

    def own_batch(
        self,
        build: Callable[[Callable[[str], bytes]], dict[str, bytes]],
        command: str,
        action: str,
        artifact: str,
        intent: str,
        targets: list[str] | None = None,
        extra: dict | None = None,
    ) -> int:
        """A batch of the server's own: the files `build` gives (from a reader of the current ones), journaled as
        the server's and signed by `own_actor`, held to land like any other. Its number."""
        from catalyst import __version__, journal, serve_landing

        actor = self.own_actor()
        if actor is None:
            raise ServeError(409, "the ledger names no actor for its fingerprints")
        name, userid = str(actor["name"]), str(actor.get("userid") or "")
        with self._write, self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            try:

                def held(path: str) -> tuple[str | None, bytes]:
                    sha = _current(c, path)
                    if sha is None or sha in EMPTY:
                        return sha, b""
                    return sha, bytes(c.execute("SELECT bytes FROM blobs WHERE sha = ?", (sha,)).fetchone()[0])

                stamp = now()
                written = []
                for path, data in build(lambda p: held(p)[1]).items():
                    before = held(path)[0]
                    written.append((path, before, blob_sha(data, len(before) if before else 40), data))
                entry = {
                    "timestamp": stamp,
                    "actor": name,
                    "command": command,
                    "action": action,
                    "artifact": artifact,
                    "targets": targets or [],
                    "intent": [intent],
                    "files": [{"path": WC + p, "before": b, "after": a} for p, b, a, _ in written],
                    "writer": f"catalyst/{__version__}",
                    "tier": "chore",
                    "via": "server",
                    **(extra or {}),
                }
                shard = f"{journal.SHARDS}/{journal.actor_slug(name)}@serve/{stamp[:7]}.jsonl"
                shard_before, shard_old = held(shard)
                shard_data = shard_old + (json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8")
                written.append(
                    (
                        shard,
                        shard_before,
                        blob_sha(shard_data, len(written[0][2] if written else shard_before or "0" * 40)),
                        shard_data,
                    )
                )
                seq = c.execute("SELECT COALESCE(MAX(seq), 0) FROM batches").fetchone()[0] + 1
                c.execute(
                    "INSERT INTO batches(seq, userid, time, message) VALUES (?, ?, ?, ?)",
                    (seq, userid or name, stamp, intent),
                )
                for path, before, after, data in written:
                    c.execute("INSERT OR IGNORE INTO blobs(sha, bytes) VALUES (?, ?)", (after, data))
                    c.execute(
                        "INSERT INTO changes(seq, path, before, after) VALUES (?, ?, ?, ?)", (seq, path, before, after)
                    )
                    _project(c, seq, path, after, data)
                serve_landing.hold(c, seq, {"name": name})  # the server's own batch lands too (design 33)
            except BaseException:
                c.execute("ROLLBACK")
                raise
            c.execute("COMMIT")
        with self.changed:
            self.changed.notify_all()
        return seq

    def fingerprint_due(self) -> bool:
        """No fingerprint written today (UTC) yet."""
        from catalyst import membership

        with self._conn() as c:
            sha = _current(c, membership.FINGERPRINTS)
            row = c.execute("SELECT bytes FROM blobs WHERE sha = ?", (sha,)).fetchone() if sha else None
        last = membership.last_fingerprint(bytes(row[0]) if row else None)
        return last is None or last.get("day") != now()[:10]

    def members_check(self) -> list[str]:
        """What `catalyst serve members check` reports: the chain and signatures, the criterion's fingerprints,
        and where the provider's group and the ledger disagree."""
        from catalyst import membership

        if self.admission is None:
            raise ServeError(409, "no membership ledger is open on this server")
        ledger = self.admission.ledger
        findings = []
        for kind in membership.KINDS:
            findings += [f"{kind} ledger: {p}" for p in ledger.verify(kind)[1]]
        with self._conn() as c:
            sha = _current(c, membership.FINGERPRINTS)
            row = c.execute("SELECT bytes FROM blobs WHERE sha = ?", (sha,)).fetchone() if sha else None
        data = bytes(row[0]) if row else b""
        recorded = [json.loads(line) for line in _lines(data)]
        last = recorded[-1] if recorded else None
        if last is None:
            findings.append("the criterion holds no fingerprint of the ledger")
        else:
            seen: dict[str, set[str]] = {}
            for fp in recorded:
                for kind, head in (fp.get("heads") or {}).items():
                    seen.setdefault(kind, set()).add(head)
            for kind in membership.KINDS:
                chain = {e["head"] for e in self._heads(kind)}
                gone = seen.get(kind, set()) - chain
                if gone:
                    findings.append(
                        f"{kind} ledger: {len(gone)} fingerprint(s) in the criterion match no entry: rewritten"
                    )
        try:
            at_provider = set(self.admission.backend.members(self.criterion, system=True))
        except Exception:
            findings.append("the identity provider cannot be asked for the criterion's members")
        else:
            findings += membership.drift(ledger.members(), at_provider)
        return findings

    # the host's commands (`catalyst serve key`, `catalyst serve members`), never over HTTP
    def init_key(self, command: str | None = None) -> str:
        """A master key for this database (fw-IDENTITY-000013): a key-management service's (`command` prints it),
        or a new one kept in the OS keychain. Never in the database: only the command that reads it."""
        from catalyst import membership

        if self.meta("members.key_command"):
            raise ServeError(409, "this server already has a master key: `catalyst serve key recover` replaces it")
        try:
            if command:
                membership.read_master(command)  # it must already print one
            else:
                command = membership.store_master(self.db, secrets.token_bytes(32))
        except membership.MembershipError as exc:
            raise ServeError(exc.status, str(exc)) from None
        self.set_meta("members.key_command", command)
        return command

    def open_ledger(
        self, actor: dict, issuer: str, members: list[str], reason: str, backend: object, master: bytes | None = None
    ) -> dict:
        """Open the criterion's membership ledger (design 32 §2.9): its keys, entry 0 adopting the provider's
        current members, then admission by it, and its first fingerprint."""
        from catalyst import membership

        if self.criterion is None:
            raise ServeError(409, "a membership ledger serves one criterion: start the server once with --criterion")
        try:
            command = membership.env_key_command() or self.meta("members.key_command")
            if not command:
                raise membership.MembershipError("no master key yet: `catalyst serve key init`", 409)
            master = master or membership.read_master(command)
            membership.Ledger.create(self._conn, master, command)
            self.set_meta("members.actor", json.dumps(actor, sort_keys=True))
            self.set_meta("members.issuer", issuer)
            ledger = membership.Ledger(self._conn, master)
            ledger.append(
                membership.record(
                    "open",
                    str(actor.get("name")),
                    reason,
                    criterion=self.criterion,
                    issuer=issuer,
                    members=sorted(set(members)),
                )
            )
        except membership.MembershipError as exc:
            raise ServeError(exc.status, str(exc)) from None
        self.open_membership(backend, master)
        return self.fingerprint("the membership ledger opened, its first fingerprint (design 32)")

    def escrow(self, holders: list[str], threshold: int) -> list[dict]:
        """The master key's break-glass shares (fw-IDENTITY-000013), one per holder."""
        from catalyst import membership

        try:
            command = membership.env_key_command() or self.meta("members.key_command")
            if not command or not membership.Ledger.is_open(self._conn):
                raise membership.MembershipError("no membership ledger is open on this server", 409)
            master = membership.read_master(command)
            membership.Ledger(self._conn, master)  # the key opens this ledger, or no share is made of it
            shares = membership.split_key(master, holders, threshold)
        except membership.MembershipError as exc:
            raise ServeError(exc.status, str(exc)) from None
        return [{**sh, "criterion": self.criterion, "created": now()} for sh in shares]

    def break_glass(self, shares: list[dict], by: list[str], reason: str, backend: object = None) -> dict:
        """Recover the master key from a quorum of shares, record it, and replace the key (every share void)."""
        from catalyst import membership

        try:
            master = membership.join_key(shares)
            ledger = membership.Ledger(self._conn, master)  # the shares are right, or this refuses
            fresh = secrets.token_bytes(32)
            command = membership.store_master(self.db, fresh)
            ledger.rewrap(fresh, command)
            ledger.append(membership.record("break-glass", ", ".join(by) or "holders", reason, holders=by))
        except membership.MembershipError as exc:
            raise ServeError(exc.status, str(exc)) from None
        self.open_membership(backend, fresh)
        return self.fingerprint(f"break-glass used by {', '.join(by) or 'holders'}: {reason} (the Admin is told)")

    def _heads(self, kind: str) -> list[dict]:
        with self._conn() as c:
            return [{"head": r[0]} for r in c.execute("SELECT head FROM ledger WHERE kind = ?", (kind,)).fetchall()]

    def _criterion(self, name: str | None) -> str | None:
        """The criterion this database serves (fw-IDENTITY-000005): named once by the operator (`--criterion`), never
        by a push, whose `catalyst.toml` is only the client's word; another name later is refused."""
        with self._conn() as c:
            row = c.execute("SELECT value FROM meta WHERE key = 'criterion'").fetchone()
            if name is None or (row and row[0] == name):
                return row[0] if row else None
            if row:
                raise ServeError(409, f"{self.db} serves the criterion {row[0]}, not {name}")
            from catalyst.identity.provider import ProviderError, criterion_name

            try:
                criterion_name(name)
            except ProviderError as exc:
                raise ServeError(422, str(exc)) from None
            c.execute("INSERT INTO meta(key, value) VALUES ('criterion', ?)", (name,))
            return name

    @contextlib.contextmanager
    def _conn(self):
        c = sqlite3.connect(self.db, timeout=30, isolation_level=None)
        try:
            yield c
        finally:
            c.close()

    # tokens (the host's commands)
    def issue(self, userid: str) -> tuple[int, str]:
        token = "cst_" + secrets.token_urlsafe(32)  # never starts with "-" (an option), and scanners can spot it
        with self._conn() as c:
            cur = c.execute("INSERT INTO tokens(hash, userid, created) VALUES (?, ?, ?)", (_hash(token), userid, now()))
            return int(cur.lastrowid or 0), token

    def revoke(self, token_id: int) -> bool:
        with self._conn() as c:
            cur = c.execute("UPDATE tokens SET revoked = ? WHERE id = ? AND revoked IS NULL", (now(), token_id))
            return cur.rowcount == 1

    def tokens(self) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT id, userid, created, revoked FROM tokens ORDER BY id").fetchall()
        return [{"id": r[0], "userid": r[1], "created": r[2], "revoked": r[3]} for r in rows]

    def user_for(self, token: str) -> str | dict | None:
        """The userid a `cst_` token was issued to; with a provider, the claims of its accepted token."""
        with self._conn() as c:
            row = c.execute("SELECT userid FROM tokens WHERE hash = ? AND revoked IS NULL", (_hash(token),)).fetchone()
        if row:
            return row[0]
        if self.provider_tokens is not None and not token.startswith("cst_"):
            return self.provider_tokens.claims(token)
        return None

    # reads
    def head(self) -> dict:
        with self._conn() as c:
            seq = c.execute("SELECT COALESCE(MAX(seq), 0) FROM batches").fetchone()[0]
            count = c.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        return {"seq": seq, "files": count, "criterion": self.criterion}

    def changes_since(self, since: int) -> dict:
        """Each path changed after batch `since`, at its current version
        (None: deleted), and the batch that is current."""
        with self._conn() as c:
            c.execute("BEGIN")
            seq = c.execute("SELECT COALESCE(MAX(seq), 0) FROM batches").fetchone()[0]
            paths = [r[0] for r in c.execute("SELECT DISTINCT path FROM changes WHERE seq > ?", (since,))]
            files = {p: _current(c, p) for p in paths}
            c.execute("COMMIT")
        return {"seq": seq, "files": files}

    def blob(self, sha: str) -> bytes | None:
        with self._conn() as c:
            row = c.execute("SELECT bytes FROM blobs WHERE sha = ?", (sha,)).fetchone()
        return bytes(row[0]) if row else None

    def missing(self, shas: list[str]) -> list[str]:
        with self._conn() as c:
            return [
                s
                for s in dict.fromkeys(shas)
                if s not in EMPTY and not c.execute("SELECT 1 FROM blobs WHERE sha = ?", (s,)).fetchone()
            ]

    # the one write
    def push(
        self,
        userid: str | dict,
        base: int,
        changes: list[dict],
        blobs: dict[str, bytes],
        message: str = "",
        parted: int | None = None,
    ) -> dict:
        """Accept a batch, whole or not at all. `parted` is the last batch its author had when the work began (by
        default `base`, the last one they have): what others published since met it only here."""
        with self._write, self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                out = self._apply(c, userid, base, changes, blobs, message)
            except BaseException:
                c.execute("ROLLBACK")
                raise
            c.execute("COMMIT")
        with self.changed:
            self.changed.notify_all()
        out["together"] = self._together(out["seq"], base if parted is None else parted)
        return out

    def _together(self, seq: int, parted: int) -> list[dict]:
        """What is wrong now that neither batch `seq` nor what others published since `parted` had alone: a case for
        each, in a batch of the server's own (FR-000630). The batch is accepted already: nothing here refuses it."""
        with self._conn() as c:
            who = c.execute("SELECT userid FROM batches WHERE seq = ?", (seq,)).fetchone()[0]
            others = c.execute(
                "SELECT ch.path, ch.before, ch.after FROM changes ch JOIN batches b ON b.seq = ch.seq "
                "WHERE ch.seq > ? AND ch.seq < ? AND b.userid != ? ORDER BY ch.seq",
                (parted, seq, who),
            ).fetchall()
            batch = c.execute("SELECT path, before, after FROM changes WHERE seq = ?", (seq,)).fetchall()
        if not parted or not others:
            return []  # nothing met
        moved: dict[str, list] = {}
        for path, before, after in others:
            moved.setdefault(path, [before, after])[1] = after
        try:  # taken back from the current files, which a later batch may have changed already
            theirs = self._taken_back({p: [before, after] for p, before, after in batch})
            return self.combined(theirs, self._taken_back(moved), who)
        except ServeError:
            return []  # no criterion to read here yet

    def _bytes(self, sha: str | None) -> bytes | None:
        return b"" if sha in EMPTY else self.blob(sha) if sha else None

    def _taken_back(self, moved: dict[str, list]) -> dict[str, bytes | None]:
        """The current files without the changes `moved` (each path's blob before and after them). In a file changed
        by others too, only the parts nobody touched since go back."""
        from catalyst import part_merge

        _, dep, _ = self.loaded()
        out: dict[str, bytes | None] = {}
        for path, (before, after) in moved.items():
            if not path.endswith(".md"):
                continue
            file = dep.root / path
            current = file.read_bytes() if file.is_file() else None
            was, then = self._bytes(before), self._bytes(after)
            if current == then:
                out[path] = was
            elif None not in (was, then, current):
                texts = [(b or b"").decode("utf-8", "replace") for b in (then, current, was)]
                out[path] = part_merge.merge_file(dep, path, *texts).text.encode("utf-8")
        return out

    def combined(self, theirs: dict[str, bytes | None], ours: dict[str, bytes | None], userid: str) -> list[dict]:
        """Open a case for each problem the current files have that neither side has alone (`combination`), `userid`
        having done our side's work."""
        from catalyst.combination import Combination

        try:
            _, dep, corpus = self.loaded()
            met = Combination(dep, theirs, ours)
            if not met.problems:
                return []
            who = str((corpus.user(userid) or {}).get("name") or userid)

            def write(case: str, files: dict[str, str]) -> None:
                self.own_batch(
                    lambda _held: {p: text.encode("utf-8") for p, text in files.items()},
                    command="catalyst serve",
                    action="create",
                    artifact=case,
                    intent="Name two changes that are each fine alone and wrong together",
                )
                self.loaded()  # the next case is numbered after this one

            return met.open_cases(self.own_actor() or {}, who, write, held=False)
        except (ServeError, OSError, ValueError) as exc:
            print(f"catalyst serve: the combination was not checked: {exc}", file=sys.stderr)
            return []

    def _apply(
        self, c, userid: str | dict, base: int, changes: list[dict], blobs: dict[str, bytes], message: str
    ) -> dict:
        for sha, data in blobs.items():
            if blob_sha(data, len(sha)) != sha:
                raise ServeError(422, f"blob {sha[:10]} does not match its content")
        rows = []
        for ch in changes:
            rows.append((safe_path(ch.get("path")), ch.get("before") or None, ch.get("after") or None))
        if not rows:
            raise ServeError(422, "nothing to push")
        if len({p for p, _, _ in rows}) != len(rows):
            raise ServeError(422, "a path is named twice in one push")
        conflicts = [
            {"path": p, "from": before, "server": cur} for p, before, _ in rows if (cur := _current(c, p)) != before
        ]
        if conflicts:
            raise ServeError(
                409,
                "files moved on the server since your version: pull, then settle each with a human",
                conflicts=conflicts,
            )

        def content(sha: str | None) -> bytes | None:
            if sha is None:
                return None
            if sha in blobs:
                return blobs[sha]
            if sha in EMPTY:
                return b""
            row = c.execute("SELECT bytes FROM blobs WHERE sha = ?", (sha,)).fetchone()
            if row is None:
                raise ServeError(422, f"blob {sha[:10]} is neither in the push nor on the server")
            return bytes(row[0])

        after_of = {p: after for p, _, after in rows}

        def pre(path: str) -> bytes | None:  # the server's version, else the pushed one (a first push)
            cur = _current(c, path)
            return content(cur) if cur else content(after_of.get(path))

        importing = c.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == 0
        if isinstance(userid, dict):  # a provider's token: the signer is its ledger line (fw-IDENTITY-000005)
            cur = _current(c, SIGNERS)
            pushed = (content(after_of[SIGNERS]),) if SIGNERS in after_of else None
            user = _provider_user(
                content(cur) if cur else None,
                pushed,
                pre(POINTER),
                userid,
                own_only=not importing,
                criterion=self.criterion,
            )
        else:
            user = _user(pre(USERS) or pre(RETIRED_USERS), userid, pre(SIGNERS))
        entries = []
        for _p, old_lines, new_lines in journal_changes(rows, content):
            entries += entries_in(old_lines, new_lines)
        for p, _before, after in rows:
            if not is_journal(p) and after is not None:
                content(after)
        names = {slug(user.get("name")), slug(user.get("git_username"))} - {""}
        journaled = set()
        for entry in entries:
            if not importing and slug(entry.get("actor")) not in names:
                raise ServeError(
                    403, f"an entry is signed by '{entry.get('actor')}', but this token is {user.get('name')}'s"
                )
            cli = str(entry.get("writer", "")).startswith("catalyst/")
            for f in entry.get("files") or []:
                if isinstance(f, dict) and str(f.get("path", "")).startswith(WC) and f.get("after") is None:
                    journaled.add((str(f["path"])[len(WC) :], None))  # removed, as a rename leaves the old name
            for path, sha in entry_shas(entry):
                journaled.add((path, sha))
                if cli:
                    content(sha)  # every version a new entry names stays verifiable
        from catalyst import edit

        table = None if importing else self._check_table(user, rows, entries, content)
        if isinstance(userid, dict) and not importing:  # the provider vouches for this signer's grants now
            self._check_grants(user, [e for e in entries if table is None or not table.by_right(e)])
            self._check_roles(user, entries)
        for p, before, after in rows:
            if not is_journal(p) and before is not None and (p, after) not in journaled:
                raise ServeError(422, f"{p} changed without a journal entry (`catalyst unrecorded`)")

        # the reconciliation level is catalyst-users' grant (fw-IDENTITY-000008); a `cst_` token's signer has none
        level = LEVELS.get(str(user.get("reconciliation") or "none"), 0)
        deleted = {p for p, _, after in rows if after is None}
        cases = {p for p, _, _ in rows if RECON_CASE.match(p)}
        for p, before, after in rows:
            if not p.endswith(".md"):
                continue
            if table is not None and cases and p == RECON_INDEX:
                continue  # regenerated from the cases, each judged on its own
            new = content(after)
            if p.startswith("reconciliations/") and "/templates/" not in p:
                said = table.case(content(before) or new) if table is not None else None
                by_role = said is not None and bool(said.decided) and not said.free
                own = said is not None and edit._same_user(user, field_of(SIGNER_FIELD, content(before) or new) or "")
                if level < LEVELS["propose"] and not own and not by_role:
                    raise ServeError(403, f"{p}: {user.get('name')} has no reconciliation rights")
                old_status, new_status = field_of(STATUS_FIELD, content(before)), field_of(STATUS_FIELD, new)
                decided = new_status is not None and (new_status.startswith("Resolved-") or new_status == "Closed")
                withdrawn = new_status == "Closed" and _own_open_proposal(user, content(before))
                if said is not None and decided and new_status != old_status and not withdrawn:
                    others = {**said.written, **said.barred}
                    if others:
                        raise ServeError(403, f"{p}: {user.get('name')} may not decide it: {edit.deciders(others)}")
                if decided and new_status != old_status and level < LEVELS["full"] and not withdrawn and not by_role:
                    raise ServeError(403, f"{p}: deciding a case needs a `full` reconciliation role")
            art = field_of(ID_FIELD, new)
            if art:
                owner = c.execute("SELECT path FROM ids WHERE id = ?", (art,)).fetchone()
                if owner and owner[0] != p and owner[0] not in deleted:
                    raise ServeError(
                        409, f"{art} is already {owner[0]} on the server", conflicts=[{"path": p, "id": art}]
                    )

        previous = c.execute("SELECT COALESCE(MAX(seq), 0) FROM batches").fetchone()[0]
        seq = previous + 1
        who = str(user.get("userid"))  # a provider's signer: its ledger userid
        c.execute("INSERT INTO batches(seq, userid, time, message) VALUES (?, ?, ?, ?)", (seq, who, now(), message))
        for sha, data in blobs.items():
            c.execute("INSERT OR IGNORE INTO blobs(sha, bytes) VALUES (?, ?)", (sha, data))
        for p, before, after in rows:
            c.execute("INSERT INTO changes(seq, path, before, after) VALUES (?, ?, ?, ?)", (seq, p, before, after))
            _project(c, seq, p, after, content(after))
        from catalyst import serve_landing

        serve_landing.hold(c, seq, user, importing)  # held until it lands (design 33, fw-STRUCTURE-000024)
        return {"seq": seq, "previous": previous, "base": base, "files": len(rows)}

    def _check_grants(self, user: dict, entries: list[dict]) -> None:
        """Refuse a push holding an entry whose command none of the signer's grants allows (fw-IDENTITY-000005): the
        CLI checks it where the change is made, which a changed client would not. Always enforced: `role_check` is
        the client's `catalyst.toml`, never the server's word."""
        from catalyst import permissions

        try:
            _, dep, _ = self.loaded()
        except ServeError:
            return  # no criterion here yet to read the commands from
        for entry in entries:
            why = permissions.entry_refusal(dep, user, entry)
            if why:
                raise ServeError(403, f"{entry.get('artifact') or 'an entry'}: {why}")

    def _check_table(
        self, user: dict, rows: list[tuple], entries: list[dict], content: Callable[[str | None], bytes | None]
    ) -> _Table | None:
        """Refuse a push of what the merge table in force, as this server holds it, gives to others (FR-000640): the
        client offers to make it a proposal, and a server cannot ask. None where the table is off, or for an admin. A
        `cst_` token proves no role, so its signer holds none here."""
        from catalyst import merge_table, permissions, provider

        try:
            _, dep, corpus = self.loaded()
        except ServeError:
            return None  # no criterion here yet
        if permissions.is_admin(user):
            return None

        def text(sha: str | None) -> str | None:
            data = content(sha)
            return None if data is None else by_hand.text_of(data)

        versions = {p: (text(b), text(a)) for p, b, a in rows if p.endswith(".md") or p == by_hand.TABLE}
        fetch = lambda sha: _or_none(content, sha)  # noqa: E731
        try:
            found = by_hand.look(
                dep, user, versions, lambda path: versions.get(path, (None, None))[0], (self.criterion, entries, fetch)
            )
        except by_hand.RefusedError as exc:
            raise ServeError(403, str(exc)) from None
        if waiting := [f for f in found if f.waits_for]:
            raise ServeError(
                403,
                f"others decide {'; '.join(f'{f.entity} ({f.waiting()})' for f in waiting)}: `catalyst share push "
                "--propose` makes it a proposal for them and publishes the rest",
            )
        return (
            _Table(dep, corpus, provider.held_role_ids(user, self.criterion), fetch)
            if merge_table.in_force(dep)
            else None
        )

    def _check_roles(self, user: dict, entries: list[dict]) -> None:
        """Refuse a push holding an entry that records a role its signer does not hold (REQ-000145): `role_ids`, and
        an approval's `roles`, the display names a gate counts. A name the roles template here does not know is left
        to the gates' own check: the push may be what adds it."""
        from catalyst import corpus, provider

        held = provider.held_role_ids(user, self.criterion)
        if self.criterion is None and user.get("administers"):  # started without --criterion: which one is unknown
            held.add(provider.CRITERION_ADMIN)
        try:
            catalogue = corpus.roles(self.loaded()[1])
        except ServeError:
            catalogue = []  # no criterion here yet to read the names from
        known = {str(r.get("name")): provider.role_id(r) for r in catalogue if r.get("name")}
        for entry in entries:
            ids, names = entry.get("role_ids") or [], entry.get("roles") or []
            if not isinstance(ids, list) or not isinstance(names, list):
                raise ServeError(422, f"{entry.get('artifact') or 'an entry'}: its roles are not a list")
            wrong = {str(r) for r in ids} - held
            # a name is the provider's word whatever the criterion: `criterion-admin` too
            wrong |= {known[str(n)] for n in names if str(n) in known} - held - set(user.get("provider_roles") or [])
            if wrong:
                raise ServeError(
                    403,
                    f"{entry.get('artifact') or 'an entry'}: it records {', '.join(sorted(wrong))}, which {user.get('name')} "
                    "does not hold",
                )

    def rebuild(self) -> None:
        """Recompute the derived tables from the batches and the blobs."""
        with self._write, self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            c.execute("DELETE FROM files")
            c.execute("DELETE FROM ids")
            for seq, p, after in c.execute("SELECT seq, path, after FROM changes ORDER BY seq, path").fetchall():
                row = c.execute("SELECT bytes FROM blobs WHERE sha = ?", (after,)).fetchone() if after else None
                _project(c, seq, p, after, bytes(row[0]) if row else None)
            c.execute("COMMIT")

    # the read side: the CLI's own views over the current files
    def tree(self) -> Path:
        """The current files, as a directory beside the database: a
        projection of the `files` table, rebuilt whenever the batch moves,
        never the truth."""
        return self.db.with_name(self.db.stem + ".tree")

    def loaded(self) -> tuple:
        """(batch, deployment, corpus) for the latest batch, loaded once per
        batch."""
        from catalyst.corpus import load_corpus
        from catalyst.deployment import DeploymentNotFound, load_working_copy

        with self._loading:
            with self._conn() as c:
                c.execute("BEGIN")
                seq = c.execute("SELECT COALESCE(MAX(seq), 0) FROM batches").fetchone()[0]
                if self._loaded and self._loaded[0] == seq:
                    c.execute("COMMIT")
                    return self._loaded
                files = dict(c.execute("SELECT path, sha FROM files").fetchall())
                manifest = self.tree().with_suffix(".json")
                try:
                    have = json.loads(manifest.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    have = {}
                root = self.tree()
                for path in set(have) - set(files):
                    (root / path).unlink(missing_ok=True)
                for path, sha in files.items():
                    if have.get(path) != sha or not (root / path).is_file():
                        data = (
                            b""
                            if sha in EMPTY
                            else c.execute("SELECT bytes FROM blobs WHERE sha = ?", (sha,)).fetchone()[0]
                        )
                        (root / path).parent.mkdir(parents=True, exist_ok=True)
                        (root / path).write_bytes(bytes(data))
                c.execute("COMMIT")
            manifest.write_text(json.dumps(files, sort_keys=True), encoding="utf-8")
            try:
                dep = load_working_copy(root)
            except DeploymentNotFound:
                raise ServeError(
                    404, "the server holds no criterion yet (`catalyst share create --driver serve`)"
                ) from None
            self._loaded = (seq, dep, load_corpus(dep))
            return self._loaded

    def batch(self) -> int:
        with self._conn() as c:
            return c.execute("SELECT COALESCE(MAX(seq), 0) FROM batches").fetchone()[0]

    def derived(self) -> tuple[list, list]:
        with self._conn() as c:
            return (
                c.execute("SELECT path, sha, seq FROM files ORDER BY path").fetchall(),
                c.execute("SELECT id, path FROM ids ORDER BY id").fetchall(),
            )


class LocalReader(Reads):
    """`catalyst serve --local`: one project's own criterion, read-only, for
    a client on this machine. Its batch is a change counter: it moves when a
    criterion file changes (polled every second), and `events` sends it."""

    read_only = True

    def __init__(self, project: Path, token: str, poll: float = 1.0):
        self.project = Path(project)
        self._token = _hash(token)
        self._stamp_lock, self._loading = threading.Lock(), threading.Lock()
        self._stamp: tuple | None = None
        self._batch = 0
        self._loaded: tuple | None = None
        self._checked: tuple | None = None
        self.changed = threading.Condition()
        self.root = self._load()[0].root
        self.refresh()
        if poll:
            threading.Thread(target=self._poll, args=(poll,), daemon=True).start()

    def _load(self) -> tuple:
        from catalyst.corpus import load_corpus
        from catalyst.deployment import load

        dep = load(self.project)
        return dep, load_corpus(dep)

    def _poll(self, every: float) -> None:
        import time

        while True:
            time.sleep(every)
            self.refresh()

    def user_for(self, token: str) -> str | None:
        return "local" if secrets.compare_digest(_hash(token), self._token) else None

    def _fingerprint(self) -> tuple:
        out = []
        for base, dirs, files in os.walk(self.root):
            dirs[:] = sorted(d for d in dirs if d not in (".git", ".venv", "__pycache__"))
            for name in sorted(files):
                path = Path(base) / name
                try:
                    st = path.stat()
                except OSError:
                    continue
                out.append((path.relative_to(self.root).as_posix(), st.st_size, st.st_mtime_ns))
        return tuple(out)

    def refresh(self) -> int:
        """The batch, moved on when a criterion file changed since last seen."""
        stamp = self._fingerprint()
        with self._stamp_lock:
            moved = stamp != self._stamp
            if moved:
                self._stamp, self._batch = stamp, self._batch + 1
            batch = self._batch
        if moved:
            with self.changed:
                self.changed.notify_all()
        return batch

    def batch(self) -> int:
        return self.refresh()

    def head(self) -> dict:
        """The batch and file count, then what this deployment runs: its
        kernel and module versions and the catalyst serving it (R6.5: a client
        sees a deployment behind the catalyst it is read with)."""
        from catalyst import __version__

        dep = self.loaded()[1]
        version = dep.root / "version.txt"
        return {
            "seq": self.batch(),
            "files": len(self._stamp or ()),
            "project": dep.pointer.get("project_name") if not dep.standalone else None,
            "kernel": version.read_text(encoding="utf-8").strip() if version.is_file() else None,
            "modules": [{"id": m.id, "version": m.version} for m in dep.installed()],
            "catalyst": __version__,
        }

    def loaded(self) -> tuple:
        batch = self.refresh()
        with self._loading:
            if not self._loaded or self._loaded[0] != batch:
                self._loaded = (batch, *self._load())
            return self._loaded

    def modules(self, path: str, query: dict[str, list[str]]) -> object:
        """Local mode only (the network and git are this machine's): the
        installed modules (`module list --json`), one module's releases
        (`/modules/<id>/available`) and the plan of upgrading it to one of
        them (`/modules/<id>/plan?to=<tag>`)."""
        from catalyst import modules

        _, dep, _ = self.loaded()
        parts = [urllib.parse.unquote(p) for p in path.strip("/").split("/")]
        try:
            if len(parts) == 1:
                return {"modules": [f.as_dict() for f in modules.verify(dep.root)]}
            if len(parts) == 3 and parts[2] == "available":
                return modules.available(dep.root, parts[1])
            if len(parts) == 3 and parts[2] == "plan":
                to = (query.get("to") or [""])[0]
                if not to:
                    raise ServeError(400, "plan needs ?to=<a release tag>")
                return modules.upgrade_plan(dep, parts[1], to)
        except modules.ModuleError as e:
            raise ServeError(404, str(e)) from None
        raise ServeError(404, f"no such endpoint: GET {path}")

    def share(self, query: dict[str, list[str]]) -> object:
        """Local mode only: what `catalyst share status --json` prints;
        `?fetch=1` asks the shared copy first (R6.25)."""
        from catalyst import store

        _, dep, _ = self.loaded()
        from catalyst.modules import clean_url

        fetch = (query.get("fetch") or ["0"])[0] in ("1", "true")
        st = store.share_for(dep).status(fetch=fetch).as_dict()
        if st.get("location"):
            st["location"] = clean_url(st["location"])  # never a token embedded in a remote URL
        return st

    def check(self) -> dict:
        """What `catalyst check --json` prints, once per change."""
        from catalyst.check import as_json, run

        batch, dep, _ = self.loaded()
        with self._loading:
            if not self._checked or self._checked[0] != batch:
                report = run(dep)
                self._checked = (
                    batch,
                    as_json(report, dep, report.failing(False)),
                )
            return self._checked[1]


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _current(c, path: str) -> str | None:
    row = c.execute("SELECT sha FROM files WHERE path = ?", (path,)).fetchone()
    return row[0] if row else None


def _project(c, seq: int, path: str, after: str | None, data: bytes | None) -> None:
    c.execute("DELETE FROM ids WHERE path = ?", (path,))
    if after is None:
        c.execute("DELETE FROM files WHERE path = ?", (path,))
        return
    c.execute("INSERT OR REPLACE INTO files(path, sha, seq) VALUES (?, ?, ?)", (path, after, seq))
    art = field_of(ID_FIELD, data) if path.endswith(".md") else None
    if art:
        c.execute("INSERT OR REPLACE INTO ids(id, path) VALUES (?, ?)", (art, path))


def _json(data: bytes | None, key: str) -> list:
    try:
        value = json.loads(data or b"{}").get(key, [])
    except (ValueError, AttributeError):
        return []
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _user(users: bytes | None, userid: str, signers: bytes | None = None) -> dict:
    """The signer a server token was issued to: a ledger line (fw-IDENTITY-000003) or, for history, a person
    registered before catalyst-users. Neither holds a grant: a `cst_` token reconciles nothing."""
    from catalyst import provider

    for line in _lines(signers):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("userid") == userid:
            return provider.as_user(entry)
    for user in _json(users, "users"):
        if user.get("userid") == userid:
            if user.get("active") is False:
                raise ServeError(403, f"{user.get('name')} is deactivated")
            return {**user, "roles": [], "reconciliation": "none"}
    raise ServeError(403, "this token's user is not a signer of the criterion")


def _lines(data: bytes | None) -> list[str]:
    return [line for line in (data or b"").decode("utf-8").splitlines() if line.strip()]


def _provider_user(
    server: bytes | None,
    pushed: tuple[bytes | None] | None,
    pointer: bytes | None,
    claims: dict,
    own_only: bool = True,
    criterion: str | None = None,
) -> dict:
    """The signer of a push made with a provider's token: the ledger's line for its issuer and subject, with every
    grant where they administer the served `criterion` (fw-IDENTITY-000011). A push may append ledger lines for its
    own identity only (`own_only`; the first push, an import, brings every signer's), and never changes or removes
    one."""
    from catalyst import provider

    lines = _lines(server)
    if pushed is not None:
        new = _lines(pushed[0])
        if not set(lines) <= set(new):
            raise ServeError(403, f"this push changes or removes lines of {SIGNERS}: it is append-only")
        for line in sorted(set(new) - set(lines)):
            try:
                entry = json.loads(line)
            except ValueError:
                raise ServeError(422, f"{SIGNERS}: a line is not JSON") from None
            if own_only and (entry.get("iss"), entry.get("sub")) != (claims.get("iss"), claims.get("sub")):
                raise ServeError(403, f"{SIGNERS}: a push adds lines for its own identity only")
        lines = new
    entries = [e for e in (json.loads(line) for line in lines) if isinstance(e, dict)]
    entry = provider.find(entries, str(claims.get("iss")), str(claims.get("sub")))
    if entry is None:
        raise ServeError(403, f"no line in {SIGNERS} for this identity: sign once with the CLI, then push")
    from catalyst.identity.provider import whoami_from_claims

    try:
        doc = json.loads(pointer or b"{}")
    except ValueError:
        doc = {}
    client = str((doc if isinstance(doc, dict) else {}).get("catalyst_client") or "catalyst")
    who = whoami_from_claims(claims, str(claims.get("iss")), client)
    user = provider.as_user(entry, list(who.roles))
    grants, level = provider.in_criterion(criterion, who)
    user.update({"groups": list(who.groups), "grants": grants, "reconciliation": level})
    user["administers"] = list(who.administers)
    user["provider_roles"] = list(who.roles)
    return user


# --- HTTP ---------------------------------------------------------------------
ORIGIN_RE = re.compile(r"^https?://[A-Za-z0-9.-]+(?::\d{1,5})?$")


def check_origin(origin: str) -> str:
    """An origin a deployment lets embed its views (owner decision B8):
    `scheme://host[:port]`, no path, no wildcard."""
    o = origin.strip().rstrip("/")
    if not ORIGIN_RE.match(o):
        raise ServeError(400, f"{origin!r} is not an origin (`https://host[:port]`, no path, no wildcard)")
    return o


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "catalyst-serve/1"
    app: Server
    # the origins whose pages may read through this server (B8): none by default
    origins: frozenset[str] = frozenset()
    _cors: str | None = None

    def log_message(self, format, *args):  # quiet: a server for a few people, not a web log
        pass

    def _send(
        self,
        status: int,
        payload: object = None,
        raw: bytes | None = None,
        batch: int | None = None,
        kind: str | None = None,
    ) -> None:
        if raw is None:
            payload = {} if payload is None else payload
            raw = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
            kind = "application/json"
        self.send_response(status)
        self.send_header("Content-Type", kind or "application/octet-stream")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("X-Content-Type-Options", "nosniff")  # the type is the one sent, never a guess
        if batch is not None:
            self.send_header("X-Catalyst-Batch", str(batch))
        if self._cors:
            self._cors_headers()
        self.end_headers()
        self.wfile.write(raw)

    def _cors_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", str(self._cors))
        self.send_header("Access-Control-Expose-Headers", "X-Catalyst-Batch")
        self.send_header("Vary", "Origin")

    def _events(self) -> None:
        """Server-sent events: the current batch on connect, then each new
        one as it lands; a comment every 15 s keeps proxies from closing."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        last = None
        try:
            while True:
                seq = self.app.batch()
                if seq != last:
                    self.wfile.write(f"event: batch\ndata: {seq}\n\n".encode())
                    last = seq
                else:
                    self.wfile.write(b": still here\n\n")
                self.wfile.flush()
                with self.app.changed:
                    self.app.changed.wait(timeout=15)
        except (BrokenPipeError, ConnectionResetError, OSError):
            return  # the client left

    def _static(self, path: str) -> None:
        """A file of the `--static` directory (`/` is its `index.html`):
        no token, since the page is what brings the token to the API. A
        path that leaves the directory, or a file not there, is a 404."""
        import mimetypes

        root = self.app.static
        if root is None:
            return self._send(404, {"error": "no such file"})
        relative = urllib.parse.unquote(path).lstrip("/") or "index.html"
        target = (root / relative).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            return self._send(404, {"error": "no such file"})
        kind = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        return self._send(
            200, raw=target.read_bytes(), kind=kind + ("; charset=utf-8" if kind.startswith("text/") else "")
        )

    def _foreign(self) -> bool:
        """With `--static`, the API answers its own page only: a request from
        another origin (a page elsewhere in the browser) is refused."""
        origin = self.headers.get("Origin")
        if getattr(self.app, "static", None) is None or origin is None or origin in self.origins:
            return False
        port = getattr(self.server, "server_port", None)
        return origin not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}")

    def _drain(self) -> None:
        """Read a request's body this handler refused before reading, so the client gets the refusal, not a
        connection reset (Windows aborts a connection closed with its body unread). Never a body too large."""
        if getattr(self, "_body_read", True):
            return
        self._body_read = True
        length = int(self.headers.get("Content-Length") or 0)
        if 0 < length <= MAX_BODY:
            self.rfile.read(length)

    def _route(self, method: str) -> None:
        self._body_read = method not in ("POST", "PUT", "PATCH")
        try:
            url = urllib.parse.urlparse(self.path)
            if getattr(self.app, "static", None) is not None and method == "GET" and not url.path.startswith(API):
                return self._static(url.path)
            origin = self.headers.get("Origin")
            if origin is not None and origin in self.origins:
                self._cors = origin  # an allowed page elsewhere: it reads, never writes (B8)
                if method != "GET":
                    raise ServeError(403, "an embedding page only reads")
            if self._foreign():
                raise ServeError(403, "this server answers its own page only (a request from another origin)")
            auth = self.headers.get("Authorization", "")
            userid = self.app.user_for(auth[7:]) if auth.startswith("Bearer ") else None
            if userid is None:
                raise ServeError(401, "a valid token is required (`catalyst share login`)")
            self.app.admit(userid)  # design 32: a ledger's server fails closed
            path = url.path.removeprefix(API)
            if path == "/members" and method in ("GET", "POST"):
                body = {}
                if method == "POST":
                    length = int(self.headers.get("Content-Length") or 0)
                    if length > 64 * 1024:
                        raise ServeError(413, "a members change is small")
                    self._body_read = True
                    body = json.loads(self.rfile.read(length) or b"{}")
                return self._send(200, self.app.members_call(userid, auth[7:], method, body))
            if getattr(self.app, "read_only", False) and (
                path in ("/changes", "/have", "/push") or path.startswith("/blobs/")
            ):
                raise ServeError(405, "this is a local, read-only view of one criterion")
            if method == "GET" and path == "/audit" and getattr(self.app, "read_only", False):
                from catalyst import audit  # local mode only: the integrity checks need the criterion's git

                _, dep, corpus = self.app.loaded()
                return self._send(200, audit.build(dep, corpus))
            if (
                method == "GET"
                and (path == "/modules" or path.startswith("/modules/"))
                and getattr(self.app, "read_only", False)
            ):
                return self._send(200, self.app.modules(path, urllib.parse.parse_qs(url.query)))
            if method == "GET" and path == "/share" and getattr(self.app, "read_only", False):
                return self._send(200, self.app.share(urllib.parse.parse_qs(url.query)))
            if method == "GET" and path == "/runs" and getattr(self.app, "read_only", False):
                from catalyst import run as runs  # local mode only: a shared server keeps nobody's runs

                return self._send(200, {"runs": runs.runs(self.app.project)})
            if method == "GET" and path == "/head":
                return self._send(200, self.app.head())
            if method == "GET" and path == "/changes":
                since = urllib.parse.parse_qs(url.query).get("since", ["0"])[0]
                return self._send(200, self.app.changes_since(int(since) if since.isdigit() else 0))
            if method == "GET" and path.startswith("/blobs/"):
                data = self.app.blob(path[len("/blobs/") :])
                return self._send(200, raw=data) if data is not None else self._send(404, {"error": "no such blob"})
            if method == "GET" and path == "/events":
                return self._events()
            if method == "GET" and path == "/check":
                return self._send(200, self.app.check(), batch=self.app.batch())
            if method == "GET" and (
                path in ("/list", "/backlog", "/journal", "/graph", "/inbox", "/commands", "/analyses", "/definitions")
                or path.startswith(("/view/", "/impact/", "/history/", "/approvals/", "/spec/", "/analyses/"))
            ):
                what, _, item = path.strip("/").partition("/")
                seq, data = self.app.read(what, urllib.parse.parse_qs(url.query), urllib.parse.unquote(item))
                return self._send(200, data, batch=seq)
            if method == "POST" and path in ("/have", "/push"):
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY:
                    raise ServeError(413, "the push is too large")
                self._body_read = True
                body = json.loads(self.rfile.read(length) or b"{}")
                if path == "/have":
                    return self._send(200, {"missing": self.app.missing([str(s) for s in body.get("shas", [])])})
                blobs = {str(k): base64.b64decode(v) for k, v in (body.get("blobs") or {}).items()}
                res = self.app.push(
                    userid,
                    int(body.get("base") or 0),
                    body.get("changes") or [],
                    blobs,
                    str(body.get("message") or ""),
                    int(body["parted"]) if body.get("parted") is not None else None,
                )
                return self._send(200, res)
            raise ServeError(404, f"no such endpoint: {method} {url.path}")
        except ServeError as e:
            if e.status != 413:  # a body too large is never read
                self._drain()
            self._send(e.status, e.payload())
        except (ValueError, TypeError) as e:
            self._drain()
            self._send(400, {"error": f"bad request: {e}"})

    def do_GET(self):  # http.server's name
        self._route("GET")

    def do_OPTIONS(self):
        """A browser's preflight for an allowed origin's read (B8); anything else is refused."""
        origin = self.headers.get("Origin")
        asked = (self.headers.get("Access-Control-Request-Method") or "").upper()
        if origin is None or origin not in self.origins or asked != "GET":
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._cors = origin
        self.send_response(204)
        self._cors_headers()
        self.send_header("Access-Control-Allow-Methods", "GET")
        self.send_header("Access-Control-Allow-Headers", "Authorization")
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        self._route("POST")


class _Server(http.server.ThreadingHTTPServer):
    """The standard threading server, binding without the reverse DNS lookup
    `HTTPServer.server_bind` makes (`socket.getfqdn`): serving never waits on
    a name server that does not answer."""

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name, self.server_port = str(host), int(port)


def make_server(
    db: Path,
    host: str = "127.0.0.1",
    port: int = 8765,
    origins: tuple[str, ...] = (),
    provider_tokens: ProviderTokens | None = None,
    criterion: str | None = None,
) -> http.server.ThreadingHTTPServer:
    allowed = frozenset(check_origin(o) for o in origins)
    handler = type("BoundHandler", (Handler,), {"app": Server(db, provider_tokens, criterion), "origins": allowed})
    return _Server((host, port), handler)


def start_fingerprints(app: Server, every: float = 3600.0) -> threading.Thread | None:
    """Once a day (checked every hour), whatever changed, the membership ledger's fingerprint (design 32 §2.4)."""
    if app.admission is None:
        return None

    def loop() -> None:
        while True:
            try:
                if app.fingerprint_due():
                    app.fingerprint()
            except Exception as exc:  # never the server's end: said, and tried again within the hour
                print(f"catalyst serve: the membership fingerprint could not be written: {exc}", file=sys.stderr)
            time.sleep(every)

    thread = threading.Thread(target=loop, name="membership-fingerprints", daemon=True)
    thread.start()
    return thread


def deployment_origins(project: Path) -> tuple[str, ...]:
    """`catalyst.toml`'s `embed_origins`: the origins, comma-separated, whose pages may read (B8)."""
    import project_file

    try:
        raw = project_file.read_dir(Path(project)).get("embed_origins") or ""
    except Exception:  # no pointer, or an unreadable one: nothing allowed
        return ()
    return tuple(o for o in (x.strip() for x in str(raw).split(",")) if o)


def make_local(
    project: Path, port: int = 0, poll: float = 1.0, static: Path | None = None, origins: tuple[str, ...] = ()
) -> tuple[http.server.ThreadingHTTPServer, str]:
    """A read-only server over one project's criterion, on loopback only, and
    its token (fresh per run, never stored). `static`: a directory whose
    files it also serves, outside `/v1` (roadmap R5.8)."""
    if static is not None and not Path(static).is_dir():
        raise ServeError(400, f"--static {Path(static).name}: not a directory")
    token = "cst_" + secrets.token_urlsafe(32)
    app = LocalReader(project, token, poll)
    app.static = Path(static).resolve() if static is not None else None
    allowed = frozenset(check_origin(o) for o in (*origins, *deployment_origins(project)))
    handler = type("LocalHandler", (Handler,), {"app": app, "origins": allowed})
    return _Server(("127.0.0.1", port), handler), token


def start_line(url: str, token: str, pid: int, static: bool) -> dict:
    """What `serve --local` prints first, for the client that started it.
    With `--static`, `page` is the page's URL with the token in its fragment,
    which a browser never sends to the server."""
    line = {"url": url, "token": token, "pid": pid}
    if static:
        line["page"] = f"{url}/#token={token}"
    return line


def default_db() -> Path:
    import project_file

    return project_file.home() / "serve" / "serve.db"


# --- the client ----------------------------------------------------------------
def credentials_file() -> Path:
    import project_file

    return project_file.home() / "credentials"


def _norm(url: str) -> str:
    return url.rstrip("/")


def token_for(url: str) -> str | None:
    if os.environ.get("CATALYST_TOKEN"):
        return os.environ["CATALYST_TOKEN"]
    try:
        return json.loads(credentials_file().read_text(encoding="utf-8")).get(_norm(url))
    except (OSError, ValueError, AttributeError):
        return None


def save_token(url: str, token: str) -> Path:
    path = credentials_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data[_norm(url)] = token
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    return path


@dataclass
class Client:
    url: str
    token: str | None

    def call(self, method: str, path: str, body: dict | None = None, raw: bool = False):
        from catalyst.store import ShareError

        if not self.token:
            raise ShareError(
                f"no token for {self.url}: `catalyst share login {self.url}` (the server's host issues one)"
            )
        data = json.dumps(body).encode("utf-8") if body is not None else None
        target = _norm(self.url) + API + path
        if urllib.parse.urlparse(target).scheme not in ("http", "https"):
            raise ShareError(f"{self.url} is not an http(s) URL")
        req = urllib.request.Request(target, data=data, method=method)  # noqa: S310 (scheme checked above)
        req.add_header("Authorization", f"Bearer {self.token}")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=120) as res:  # noqa: S310 (scheme checked above)
                out = res.read()
        except urllib.error.HTTPError as e:
            try:
                payload = json.loads(e.read() or b"{}")
            except ValueError:
                payload = {}
            raise ServeError(
                e.code, str(payload.get("error") or e.reason), **{k: v for k, v in payload.items() if k != "error"}
            ) from None
        except urllib.error.URLError as e:
            raise ShareError(f"cannot reach {self.url}: {e.reason}") from None
        return out if raw else json.loads(out or b"{}")


def _git(root: Path, *args: str, input: bytes | None = None) -> bytes:
    res = subprocess.run(["git", "-C", str(root), *args], input=input, capture_output=True, check=False)
    if res.returncode != 0:
        from catalyst.store import ShareError

        raise ShareError(f"git {args[0]} failed in {root}: {res.stderr.decode('utf-8', 'replace').strip()}")
    return res.stdout


def tracked(root: Path) -> dict[str, str]:
    """Every file the criterion shares (what git would track), with the blob
    id of its content; the blobs are written to the criterion's git."""
    paths = [
        p
        for p in _git(root, "ls-files", "-z", "-co", "--exclude-standard").decode("utf-8").split("\0")
        if p and "\n" not in p and (root / p).is_file()
    ]
    paths = sorted(set(paths))
    if not paths:
        return {}
    shas = _git(root, "hash-object", "-w", "--stdin-paths", input="\n".join(paths).encode("utf-8") + b"\n").split()
    return dict(zip(paths, (s.decode() for s in shas), strict=True))


def read_blobs(root: Path, shas: list[str]) -> dict[str, bytes]:
    """The blobs the criterion's git has, among `shas` (an empty file's
    always)."""
    found = {s: b"" for s in shas if s in EMPTY}
    shas = [s for s in shas if s not in EMPTY]
    if not shas:
        return found
    out = _git(root, "cat-file", "--batch", input="".join(f"{s}\n" for s in shas).encode())
    i = 0
    while i < len(out):
        nl = out.index(b"\n", i)
        header = out[i:nl].split()
        i = nl + 1
        if len(header) == 3 and header[1] == b"blob":
            size = int(header[2])
            found[header[0].decode()] = out[i : i + size]
            i += size + 1
    return found


def store_blobs(root: Path, blobs: dict[str, bytes]) -> None:
    """Write blobs into the criterion's git, checking each one's id."""
    if not blobs:
        return
    with tempfile.TemporaryDirectory() as tmp:
        names = []
        for sha, data in blobs.items():
            (Path(tmp) / sha).write_bytes(data)
            names.append(str(Path(tmp) / sha))
        got = _git(root, "hash-object", "-w", "--no-filters", "--stdin-paths", input="\n".join(names).encode() + b"\n")
    if [s.decode() for s in got.split()] != list(blobs):
        raise ServeError(422, "a blob from the server does not match its id")


@dataclass
class ServePreview:
    url: str
    changes: list[dict] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not self.changes

    def describe(self) -> str:
        if self.empty:
            return "nothing to publish: the criterion matches its shared copy"
        lines = [f"publish to {self.url} ({len(self.changes)} file(s)):"]
        for ch in self.changes:
            mark = "A" if ch["before"] is None else "D" if ch["after"] is None else "M"
            lines.append(f"  {mark} {ch['path']}")
        return "\n".join(lines)


@dataclass
class ServeShare:
    """The `serve` share driver: a `catalyst serve` server."""

    dep: object
    driver: str = "serve"
    cases: list[str] = field(default_factory=list)  # the `RECON-` cases its pulls opened for what the person disputes
    proposed: list[str] = field(default_factory=list)  # the proposals its pushes made of what others decide

    @property
    def root(self) -> Path:
        return self.dep.root  # type: ignore[attr-defined]

    @property
    def url(self) -> str:
        from catalyst.store import ShareError

        url = self.dep.pointer.get("share_url")  # type: ignore[attr-defined]
        if not url:
            raise ShareError('catalyst.toml has share = "serve" but no share_url')
        return str(url)

    def client(self) -> Client:
        """With an identity provider, the provider's access token (fw-IDENTITY-000005); else this server's."""
        from catalyst import provider

        token = os.environ.get("CATALYST_TOKEN")
        doc = provider.pointer(self.dep) if not token else None  # type: ignore[arg-type]
        if doc is not None:
            try:
                token = provider.access_token(doc)
            except provider.ProviderError:
                token = None
        return Client(self.url, token or token_for(self.url))

    # what this criterion last saw of the server
    def _state_file(self) -> Path:
        from catalyst.lock import state_dir

        return state_dir(self.root) / "serve.json"

    def base(self) -> dict:
        """The server's files as this copy last had them, at batch `seq`; `parted`, the batch before others' work was
        pulled into work not published yet, when there is some."""
        try:
            data = json.loads(self._state_file().read_text(encoding="utf-8"))
            if data.get("url") == _norm(self.url):
                kept = {"parted": int(data["parted"])} if data.get("parted") is not None else {}
                return {"seq": int(data.get("seq", 0)), "files": dict(data.get("files") or {}), **kept}
        except (OSError, ValueError, AttributeError):
            pass
        return {"seq": 0, "files": {}}

    def _save(self, base: dict) -> None:
        path = self._state_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"url": _norm(self.url), **base}, indent=1, sort_keys=True), encoding="utf-8")

    def changes(self) -> list[dict]:
        base, local = self.base()["files"], tracked(self.root)
        return [
            {"path": p, "before": base.get(p), "after": local.get(p)}
            for p in sorted(set(base) | set(local))
            if base.get(p) != local.get(p)
        ]

    # the Share protocol
    def info(self) -> dict:
        return {"driver": self.driver, "location": self.url, "capabilities": ["pull", "push", "verified-signers"]}

    def status(self, fetch: bool = False):
        from catalyst.store import ShareStatus

        base = self.base()
        behind = None
        if fetch:
            behind = int(self.client().call("GET", "/head")["seq"]) - base["seq"]
        return ShareStatus(self.driver, self.url, None, [c["path"] for c in self.changes()], None, behind, "serve")

    def head(self) -> str | None:
        seq = self.base()["seq"]
        return f"batch {seq}" if seq else None

    def by_hand(self, signer: dict) -> list[by_hand.Finding]:
        """What `signer` would publish, by the merge table in force (`by_hand`): from what the server gave last."""
        from catalyst.store import ShareError

        def looked(path: str) -> bool:
            return path.endswith(".md") or path == by_hand.TABLE

        rows = [(c["path"], c["before"], c["after"]) for c in self.changes() if looked(c["path"])]
        before = read_blobs(self.root, sorted({b for _, b, _ in rows if b}))
        versions = {
            p: (by_hand.text_of(before[b]) if b in before else None, by_hand.read_text(self.root / p) if a else None)
            for p, b, a in rows
            if not b or b in before
        }
        try:
            return by_hand.look(self.dep, signer, versions, lambda path: versions.get(path, (None, None))[0])  # type: ignore[arg-type]
        except by_hand.RefusedError as exc:
            raise ShareError(str(exc)) from None

    def preview(self, fetch: bool = True) -> ServePreview:
        return ServePreview(self.url, self.changes())

    def push(
        self,
        signer: dict,
        message: str,
        open_pr: bool = True,
        answers: Mapping[str, str] | None = None,
        _again: int | None = 3,
    ) -> dict:
        """Publish every change as one batch. When files moved on the server, what was published there is pulled,
        merged with it as `pull` does (`answers` are the person's), and the push tried again, up to `_again` times.
        First, what others decide of the changes becomes proposals, once `answers` say so (`by_hand`)."""
        from catalyst.store import ShareError, UnansweredError

        try:
            self.proposed += by_hand.settle(
                self.dep,  # type: ignore[arg-type]
                signer,
                self.by_hand(signer),
                answers or {},
                "catalyst share push",
            )
        except by_hand.RefusedError as exc:
            raise ShareError(str(exc)) from None
        changes = self.changes()
        if not changes:
            return {"branch": None, "commits": 0, "pull_request": None, "regenerated": [], "seq": self.base()["seq"]}
        shas = {c["after"] for c in changes if c["after"]}
        old = read_blobs(self.root, [c["before"] for c in changes if c["before"] and is_journal(c["path"])])
        new = read_blobs(self.root, [c["after"] for c in changes if c["after"] and is_journal(c["path"])])
        blobs_known = {**old, **new}
        rows = [(c["path"], c["before"], c["after"]) for c in changes if is_journal(c["path"])]
        try:
            journal_rows = journal_changes(rows, lambda sha: blobs_known.get(sha) if sha else None)
        except ServeError as e:
            raise ShareError(str(e)) from None
        for path, old_lines, new_lines in journal_rows:
            if new_lines is None:
                continue
            try:
                found = entries_in(old_lines, new_lines)
            except ServeError as e:
                raise ShareError(f"{path}: {e}") from None
            shas |= {sha for e in found for sha in [*(s for _, s in entry_shas(e)), *merge_record.shas(e)]}
        client = self.client()
        retries = 0 if _again is None else _again
        missing = client.call("POST", "/have", {"shas": sorted(shas)})["missing"]
        blobs = read_blobs(self.root, missing)
        try:
            res = client.call(
                "POST",
                "/push",
                {
                    "base": self.base()["seq"],
                    "parted": self.base().get("parted", self.base()["seq"]),
                    "message": message,
                    "changes": changes,
                    "blobs": {k: base64.b64encode(v).decode() for k, v in blobs.items()},
                },
            )
        except ServeError as e:
            moved = e.details.get("conflicts", [])
            if retries and moved and all("server" in c for c in moved):
                try:
                    self.pull(lambda: signer, answers)
                except UnansweredError as asked:
                    raise UnansweredError(asked.questions, "push refused, nothing published") from None
                except ShareError:
                    pass  # what cannot be merged moved: the refusal below names every file
                else:
                    return self.push(signer, message, open_pr, answers, retries - 1)
            detail = "".join(f"\n  {c.get('path')}" for c in moved)
            raise ShareError(f"push refused, nothing published: {e}{detail}") from None
        base = self.base()
        for c in changes:
            if c["after"] is None:
                base["files"].pop(c["path"], None)
            else:
                base["files"][c["path"]] = c["after"]
        base.pop("parted", None)  # published: what comes next is made with all this copy holds
        if res["previous"] == base["seq"]:
            base["seq"] = res["seq"]  # nothing of anyone else's in between
        self._save(base)
        done = {"branch": None, "commits": res["files"], "pull_request": None, "regenerated": [], "seq": res["seq"]}
        return {**done, "cases": self.cases, "together": res.get("together") or [], "proposed": self.proposed}

    def pull(self, signer: Callable[[], dict] | None = None, answers: Mapping[str, str] | None = None) -> str:
        """Bring what the server holds. An entity or a rule document changed on both sides is merged part by part
        (`shared_merge`), and what catalyst generates by what each side changed (`generated`), journaled as
        `signer`'s. A part both changed is asked about: `answers` holds the person's. Without one, and for any other
        file changed on both sides, it stops with no file changed, and journals that. Without a `signer`, nothing is
        merged and nothing journaled."""
        from catalyst import journal
        from catalyst.store import ShareError, UnansweredError

        client, base, started = self.client(), self.base(), self.base()
        data = client.call("GET", f"/changes?since={base['seq']}")
        incoming = {safe_path(p): sha for p, sha in data["files"].items()}
        local = tracked(self.root) if incoming else {}
        met = self._meet(client, base["files"], incoming, local, answers or {}, merging=signer is not None)
        found = met.found
        clashes = sorted(p for p in found if p not in met.planned)
        merged = self._merge(client, found, clashes) if signer is not None else {}
        clashes = [p for p in clashes if p not in merged]
        if clashes:
            if signer is not None:
                self._journal_stop(client, signer, clashes, found)
            raise ShareError(
                "pull stopped, no file changed: changed here and on the server — publish or set aside your "
                "version, then pull; a human settles the difference (a RECON- case):\n  " + "\n  ".join(clashes)
            )
        if met.unanswered and signer is not None:
            self._journal_stop(client, signer, sorted({q.path for q in met.unanswered}), found)
            raise UnansweredError(met.unanswered, "pull stopped, no file changed")
        # refused here, before anything is written
        who = signer() if (merged or met.planned) and signer is not None else None
        if who is not None:
            self._check_disputes(met, who)

        def fetch(shas: set[str]) -> dict[str, bytes]:
            have = read_blobs(self.root, sorted(shas))
            got = {}
            for sha in sorted(shas - set(have)):
                try:
                    body = client.call("GET", f"/blobs/{sha}", raw=True)
                except ServeError as e:
                    if e.status == 404:
                        continue  # a pre-CLI entry's version nobody kept
                    raise
                if blob_sha(body, len(sha)) != sha:
                    raise ShareError(f"blob {sha[:10]} from the server does not match its id")
                got[sha] = body
            store_blobs(self.root, got)
            return {**have, **got}

        contents = fetch({sha for sha in incoming.values() if sha})
        lost = sorted(p for p, sha in incoming.items() if sha and sha not in contents)
        if lost:
            raise ShareError("the server lacks the current version of: " + ", ".join(lost))
        named = set()
        for p, sha in incoming.items():
            if is_journal(p) and sha:
                here = self.root / p
                if not here.is_file() and p.endswith(".zip"):
                    here = self.root / p.removesuffix(".zip")  # the shard the incoming archive rotated
                mine = shard_bytes(here.name, here.read_bytes()) if here.is_file() else b""
                try:
                    for e in entries_in(mine, shard_bytes(p, contents[sha])):
                        named |= {s for _, s in entry_shas(e)} | merge_record.shas(e)
                except ServeError:
                    raise ShareError(f"{p}: the server's shard does not extend this one") from None
        fetch(named)
        for p, sha in incoming.items():
            target = self.root / p
            if sha is None:
                target.unlink(missing_ok=True)
            elif p in merged:
                target.write_bytes(merged[p])
            elif p in met.names:
                continue  # written with its parts merged, below
            elif local.get(p) != sha:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(contents[sha])
        journal.pin(self.root, named | {s for s in incoming.values() if s})
        for p, sha in incoming.items():
            if sha is None:
                base["files"].pop(p, None)
            else:
                base["files"][p] = sha
        if incoming:
            mine = {p for p in {*started["files"], *local} if local.get(p) != started["files"].get(p)}
            if any(p not in incoming or local.get(p) != incoming[p] for p in mine):
                base.setdefault("parted", base["seq"])  # work not published yet, begun before this
            else:
                base.pop("parted", None)
        base["seq"] = int(data["seq"])
        self._save(base)
        if who is not None:
            self._journal_merge(who, met)
        return f"batch {base['seq']}"

    def _meet(
        self,
        client: Client,
        base: dict[str, str],
        incoming: dict[str, str | None],
        local: dict[str, str],
        answers: Mapping[str, str],
        merging: bool,
    ) -> shared_merge.Meeting:
        """What changed here and on the server since the version this copy last had, merged part by part when
        `merging`. A file one of whose versions nobody has is left out of that: never guessed."""
        held: dict[str, bytes | None] = {}

        def read(sha: str) -> bytes:
            if sha not in held:
                held[sha] = read_blobs(self.root, [sha]).get(sha)
                if held[sha] is None and sha in incoming.values():
                    held[sha] = client.call("GET", f"/blobs/{sha}", raw=True)
            data = held[sha]
            if data is None:
                raise LookupError(sha)
            return data

        found = {
            p: (base.get(p), sha, local.get(p))
            for p, sha in incoming.items()
            if local.get(p) != base.get(p) and local.get(p) != sha
        }
        names: dict[str, set[str]] = {}
        if merging and found:
            ours = {p: (base.get(p), local.get(p)) for p in {*base, *local} if base.get(p) != local.get(p)}
            shared = {p: (base.get(p), sha) for p, sha in incoming.items()}
            names = shared_merge.follow_renames(ours, shared, found, read)
        met = shared_merge.Meeting(self.dep, found, names, read, answers)  # type: ignore[arg-type]
        if not merging:
            met.planned, met.asked = {}, []
        return met

    def _check_disputes(self, met: shared_merge.Meeting, signer: dict) -> None:
        """Refuse, before a file changes, a dispute the server would refuse: opening a case needs the level it checks."""
        from catalyst.edit import reconciliation_level
        from catalyst.store import ShareError

        try:
            if met.disputed and reconciliation_level(self.dep, signer)[0] == "none":  # type: ignore[arg-type]
                raise shared_merge.DisputeRefusedError(
                    f"{signer.get('name')} has no reconciliation rights here (no role grants `propose` or `full`): "
                    "take the shared version, or ask who grants roles"
                )
            met.check(signer)
        except shared_merge.DisputeRefusedError as exc:
            raise ShareError(f"nothing was changed or published: {exc}") from None

    def _merge(self, client: Client, found: merge_record.Found, clashes: list[str]) -> dict[str, bytes]:
        """The files changed on both sides whose difference is generated content only, merged."""
        from catalyst import generated

        out: dict[str, bytes] = {}
        for p in clashes:
            was, sha, _ = found[p]
            here = self.root / p
            if sha is None or not here.is_file() or generated.merger(self.dep, p) is None:  # type: ignore[arg-type]
                continue
            started = read_blobs(self.root, [was]).get(was) if was else b""
            if started is None:
                continue  # the version both started from is not here: never guessed
            theirs = read_blobs(self.root, [sha]).get(sha)
            if theirs is None:
                theirs = client.call("GET", f"/blobs/{sha}", raw=True)
            data = generated.merge(self.dep, p, started, here.read_bytes(), theirs)  # type: ignore[arg-type]
            if data is not None:
                out[p] = data
        return out

    def _journal_stop(
        self, client: Client, signer: Callable[[], dict], stopped: list[str], found: merge_record.Found
    ) -> None:
        """Journal that the pull stopped, keeping the server's versions of the files so that the conflict can be
        judged here. Someone who cannot sign now still learns of the conflict: it is then not recorded."""
        from catalyst.ids import IdError

        try:
            who = signer()
        except IdError:
            return
        theirs = {shared for _, shared, _ in found.values() if shared}
        missing = theirs - set(read_blobs(self.root, sorted(theirs)))
        try:
            store_blobs(self.root, {sha: client.call("GET", f"/blobs/{sha}", raw=True) for sha in sorted(missing)})
        except ServeError:
            return  # a version the server cannot give is no version to record
        merge_record.stop(self.dep, who, "catalyst share pull", "pull stopped", stopped, found)  # type: ignore[arg-type]

    def _journal_merge(self, signer: dict, met: shared_merge.Meeting) -> None:
        """Write what merged part by part and the disputes' cases, rewrite the indexes from them, and journal every
        file the pull merged, its authors named and its three versions kept."""
        from catalyst import gates, indexes, journal
        from catalyst.corpus import load_corpus
        from catalyst.deployment import load, load_working_copy

        dep = load_working_copy(self.root) if self.dep.standalone else load(self.dep.project_root)  # type: ignore[attr-defined]
        found = met.found
        cases = met.write(dep, signer, "catalyst share pull")
        self.cases += [c for c in cases.values() if c not in self.cases]
        changed = [str(c.path) for c in indexes.regenerate(dep, load_corpus(dep))]
        authors = gates.merged_authors(dep, {journal.WC + p: [b for b in v[1:] if b] for p, v in found.items()})
        held = merge_record.versions(found)
        # a renamed file's old name whose removal was journaled last, by the rename itself, is recorded already
        last = journal.last_after(dep)
        gone = {p for p in met.names if not (self.root / p).is_file() and last.get(journal.WC + p) is None}
        journal.pin(self.root, merge_record.shas({"versions": held}))
        journal.append(
            dep,
            journal.AppendRequest(
                command="catalyst share pull",
                action="update",
                artifact="files merged with the shared copy",
                targets=[],
                intent=[
                    "These files changed here and on the server: entities and rules merged part by part, indexes and "
                    "the signers ledger by what each side added and removed."
                ],
                files=[str(self.root / p) for p in sorted({*found, *met.names} - gone)],
                actor=str(signer.get("git_username") or signer.get("name")),
                allow_unchanged=True,
                derived=changed,
                extra={**(authors or {}), **({"versions": held} if held else {}), **met.record(cases)},
            ),
        )


def create(dep, url: str, signer: dict) -> list[str]:
    """Share a criterion through a server for the first time: name it in
    catalyst.toml (journaled, signed by `signer`), then push every file.
    Call only with the user's assent."""
    import subprocess as sp

    import project_file
    from catalyst import journal
    from catalyst.deployment import load
    from catalyst.store import ShareError

    toml = project_file.find(dep.project_root)
    if toml is None or toml.name != project_file.NAME:
        raise ShareError("sharing through a server needs a catalyst.toml (`catalyst migrate --apply` first)")
    data = project_file.read(toml)
    data.update({"share": "serve", "share_url": _norm(url)})
    project_file.write(toml, data)
    in_repo = (
        sp.run(
            ["git", "-C", str(dep.project_root), "rev-parse", "--git-dir"], capture_output=True, check=False
        ).returncode
        == 0
    )
    if in_repo:
        sp.run(["git", "-C", str(dep.project_root), "add", "--", toml.name], capture_output=True, check=False)
    shared = load(dep.project_root)
    journal.append(
        shared,
        journal.AppendRequest(
            command="catalyst share create",
            action="update",
            artifact="deployment shared",
            targets=[],
            intent=[
                f"The criterion is shared through the server {_norm(url)}; a collaborator joins with `catalyst open`."
            ],
            files=[str(toml)] if in_repo else [str(shared.root / "version.txt")],
            actor=str(signer.get("git_username") or signer.get("name")),
            allow_unchanged=True,
            tier="chore",
        ),
    )
    res = ServeShare(shared).push(signer, "share create")
    return [
        f'catalyst.toml: share = "serve", share_url = "{_norm(url)}" (staged, not committed)',
        f"published {res['commits']} file(s) as batch {res['seq']}",
    ]


def join(project: Path, runtime: bool = True) -> str:
    """Bring a served criterion to this machine: an empty criterion in
    catalyst's home, filled by a pull, with its runtime."""
    import types

    import project_file
    from catalyst.store import ShareError

    data = project_file.read_dir(project)
    name = project_file.project_name(data)
    if not name:
        raise ShareError("catalyst.toml names no project")
    target = project_file.home_criterion(name)
    probe = ServeShare(types.SimpleNamespace(root=target, pointer=data, project_root=project))
    try:
        probe.client().call("GET", "/head")  # nothing is created on this machine before the server says yes
    except ServeError as e:
        raise ShareError(f"{probe.url}: {e}") from None
    if not (target / ".git").exists():
        target.mkdir(parents=True, exist_ok=True)
        _git(target, "init", "-q")
    exclude = Path(_git(target, "rev-parse", "--git-path", "info/exclude").decode().strip())
    exclude = exclude if exclude.is_absolute() else target / exclude
    if "/.venv" not in (exclude.read_text(encoding="utf-8") if exclude.is_file() else ""):
        exclude.parent.mkdir(parents=True, exist_ok=True)
        with exclude.open("a", encoding="utf-8") as fh:
            fh.write("/.venv\n")  # the runtime is this machine's, never shared
    dep = types.SimpleNamespace(root=target, pointer=data, project_root=project)
    out = ServeShare(dep).pull()
    if runtime:
        from catalyst import runtime as rt

        with tempfile.TemporaryDirectory() as tmp:
            pyz = rt.own_pyz(Path(tmp))
            rt.install_into(target, rt.pyz_version(pyz), pyz)
    return out
