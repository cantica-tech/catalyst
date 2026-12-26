"""catalyst's signals in a source commit's message, and the review that writes them (fw-STRUCTURE-000035, 000036;
ADR-000051, REQ-000129).

A source commit carries, as git trailers of its message, one line each:

    Catalyst-Note: -1 <what changed>
    Catalyst-Warning: 0 [<rule or ID>] <why>
    Catalyst-Break: 1 [<rule or ID>] <why>

(the rule, gate rule or ID a warning or a break is about in brackets, when it names one), the number being the signal's value: a note informs (it is always written for a change to the source, so the
criterion can onboard its files), a warning asks for a look, a break says a rule does not hold. catalyst writes and
rewrites only its own trailers. `Catalyst-Ack: <why>` is a person's acknowledgement of a break they could settle and
chose to commit anyway.

The commit hook reviews the staged change deterministically (`review_staged`); the source's monitor (`catalyst
monitor`, run by a Criterion Admin, an Admin or a single-user criterion's jōshi) onboards each new commit with its
signals (`monitor`); a person holding the rule grant settles a warning or a break (`settle`).
"""

from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from catalyst.deployment import Deployment

KINDS = {"note": ("Catalyst-Note", -1), "warning": ("Catalyst-Warning", 0), "break": ("Catalyst-Break", 1)}
ACK = "Catalyst-Ack"
TRAILER_RE = re.compile(r"^(Catalyst-(?:Note|Warning|Break)):\s*(-?\d+)\s*(.*)$")
ACK_RE = re.compile(rf"^{ACK}:\s*(\S.*)$")
SUBJECT_RE = re.compile(r"^\[([^\]\s]+)\]\s*(.*)$")
RULE_GRANT = "rule"
#: how many paths a note names before it says how many more
NOTE_PATHS = 20


@dataclass(frozen=True)
class Signal:
    kind: str  # note, warning, break
    text: str
    subject: str | None = None  # the rule or entity it is about, when it names one

    @property
    def level(self) -> int:
        return KINDS[self.kind][1]

    def trailer(self) -> str:
        key, level = KINDS[self.kind]
        about = f"[{self.subject}] " if self.subject else ""
        return f"{key}: {level} {about}{self.text}".rstrip()

    def as_dict(self) -> dict:
        return {"kind": self.kind, "level": self.level, "subject": self.subject, "text": self.text}


def parse(message: str) -> list[Signal]:
    """The signals a message carries (its trailers, wherever they are)."""
    out = []
    by_key = {key: kind for kind, (key, _) in KINDS.items()}
    for line in message.splitlines():
        m = TRAILER_RE.match(line.strip())
        if not m:
            continue
        rest = m.group(3).strip()
        s = SUBJECT_RE.match(rest)
        subject, text = (s.group(1), s.group(2)) if s and by_key[m.group(1)] != "note" else (None, rest)
        out.append(Signal(by_key[m.group(1)], text, subject))
    return out


def acknowledged(message: str) -> str | None:
    """A break's acknowledgement in the message (`Catalyst-Ack: <why>`), or None."""
    for line in message.splitlines():
        m = ACK_RE.match(line.strip())
        if m:
            return m.group(1).strip()
    return None


def with_signals(message: str, signals: list[Signal]) -> str:
    """The message with catalyst's own trailers replaced by `signals`, before git's comment lines; the person's text,
    their other trailers and an acknowledgement are kept."""
    lines = message.splitlines()
    comments_at = len(lines)
    while comments_at > 0 and (lines[comments_at - 1].startswith("#") or not lines[comments_at - 1].strip()):
        comments_at -= 1
    body = [line for line in lines[:comments_at] if not TRAILER_RE.match(line.strip())]
    while body and not body[-1].strip():
        body.pop()
    tail = lines[comments_at:]
    trailers = [s.trailer() for s in signals]
    if not trailers:
        return "\n".join(body + tail) + "\n"
    last = body[-1] if body else ""
    joined = bool(body) and re.match(r"^[A-Za-z-]+: ", last) is not None  # an existing trailer block: join it
    out = body + ([] if joined or not body else [""]) + trailers
    return "\n".join(out + (["", *tail] if tail and tail[0].strip() else tail)) + "\n"


# --- the deterministic review --------------------------------------------------------------------------------
def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(["git", "-C", str(repo), *args], check=False, capture_output=True, text=True, encoding="utf-8")
    return res.stdout if res.returncode == 0 else ""


def _note(changes: list[tuple[str, str]]) -> Signal | None:
    """The commit-note: the files added (+), changed (~) and deleted (-)."""
    if not changes:
        return None
    mark = {"A": "+", "M": "~", "D": "-", "T": "~"}
    shown = [f"{mark.get(status[:1], '~')}{path}" for status, path in changes[:NOTE_PATHS]]
    more = f" (+{len(changes) - NOTE_PATHS} more)" if len(changes) > NOTE_PATHS else ""
    return Signal("note", f"onboards {len(changes)} file(s): {', '.join(shown)}{more}")


def _name_status(raw: str) -> list[tuple[str, str]]:
    tokens = [t for t in raw.split("\0") if t]
    out = []
    i = 0
    while i + 1 < len(tokens):
        status = tokens[i]
        if status[:1] in "RC" and i + 2 < len(tokens):  # renames and copies name two paths
            out += [("D", tokens[i + 1]), ("A", tokens[i + 2])]
            i += 3
            continue
        out.append((status, tokens[i + 1]))
        i += 2
    return out


def governed(dep: Deployment, changes: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """The changes to files the deployment governs (not a nested deployment's, not opted out)."""
    from catalyst.scope import governs

    return [(s, p) for s, p in changes if governs(dep.project_root, p)]


def staged_changes(dep: Deployment) -> list[tuple[str, str]]:
    """The staged changes the deployment governs, paths relative to its project root."""
    raw = _git(dep.project_root, "diff", "--cached", "--name-status", "--relative", "-z")
    return governed(dep, _name_status(raw))


def commit_changes(dep: Deployment, sha: str) -> list[tuple[str, str]]:
    """A commit's changes the deployment governs."""
    raw = _git(
        dep.project_root, "diff-tree", "--no-commit-id", "-r", "--name-status", "--relative", "-z", "--root", sha
    )
    return governed(dep, _name_status(raw))


def findings(
    dep: Deployment,
    corpus,
    message: str,
    changes: list[tuple[str, str]],
    moment: datetime | None = None,
    status_at=None,
) -> list[Signal]:
    """The deterministic review of a change and its message: the note, a cited ID resolving to nothing (a warning),
    a cited artifact in a state a block rule of the pull-request gate forbids (a break). A commit made earlier is
    judged as the gate judges it, by each cited artifact's Status at `moment` (its date, read through `status_at`, a
    `pr_gates.StatusAt`); without them, by the Status now, as the commit hook does for the commit being made
    (BUG-000108)."""
    from catalyst import pr_gates
    from catalyst.trace import cited, resolves

    out: list[Signal] = []
    note = _note(changes)
    if note:
        out.append(note)
    text = "\n".join(line for line in message.splitlines() if not TRAILER_RE.match(line.strip()))
    all_ids = corpus.all_ids()
    for token in dict.fromkeys(cited(text)):
        if not resolves(corpus, token, all_ids):
            out.append(Signal("warning", "is cited, but resolves to nothing in this deployment", token))
    blocks = [r for r in pr_gates.rules(dep).block if r.check == "cited-state"]
    for rule_id, why in pr_gates.breaches(dep, corpus, text, blocks, moment, status_at):
        out.append(Signal("break", why, rule_id))
    return out


def review_staged(dep: Deployment, corpus, message: str) -> list[Signal]:
    """The signals the commit hook writes for the change being committed; none when it touches no governed file."""
    changes = staged_changes(dep)
    return findings(dep, corpus, message, changes) if changes else []


def holds_rule_grant(user: dict | None) -> bool:
    """Whether a signer may settle a break: `cmd:rule` or `cmd:*` (fw-IDENTITY-000017)."""
    grants = {str(g)[4:] for g in (user or {}).get("grants") or [] if str(g).startswith("cmd:")}
    return bool(grants & {RULE_GRANT, "*"})


# --- the monitor -----------------------------------------------------------------------------------------------
@dataclass
class Onboarded:
    sha: str
    subject: str
    signals: list[Signal] = field(default_factory=list)
    entries: int = 0
    recorded_only: bool = False  # journaled before it was made: only its signals were recorded (BUG-000070)


def may_monitor(dep: Deployment, user: dict) -> str | None:
    """Why `user` may not monitor the source's git, or None: a Criterion Admin of it or an Admin (`cmd:*`), or, in a
    single-user criterion, its jōshi (ADR-000051, decision 5)."""
    from catalyst import joshi

    if joshi.active(dep):
        return None if joshi.assent(dep, user) else "in a single-user criterion only its jōshi monitors the source"
    name = (dep.pointer or {}).get("project_name")
    admin = "cmd:*" in (user.get("grants") or []) or (name and name in (user.get("administers") or []))
    return None if admin else "only a Criterion Admin of this criterion, or an Admin, monitors its source's git"


BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,200}$")


def branch_rev(dep: Deployment, branch: str, fetch: bool = True) -> str:
    """The ref the monitor reads for the source's branch `branch`: `origin`'s, fetched first, when the source has
    that remote and it has the branch; else the local branch. Refused when neither exists, or the name could be read
    as an option or a range."""
    from catalyst import journal

    if not BRANCH_RE.match(branch) or ".." in branch:
        raise journal.JournalError(f"{branch!r} is not a branch name")
    root = dep.project_root
    if fetch and _git(root, "remote", "get-url", "origin").strip():
        done = subprocess.run(
            ["git", "-C", str(root), "fetch", "-q", "origin", branch], check=False, capture_output=True, text=True
        )
        if done.returncode != 0:
            print(f"catalyst: could not fetch {branch} from origin: {done.stderr.strip()}", file=sys.stderr)
    for ref in (f"refs/remotes/origin/{branch}", f"refs/heads/{branch}"):
        if _git(root, "rev-parse", "--verify", "-q", ref).strip():
            return ref
    raise journal.JournalError(f"no branch {branch} in the source, locally or at origin")


def pending(dep: Deployment, rev: str = "HEAD") -> list:
    """The source's commits after the baseline, in the history of `rev`, whose changes the journal does not record,
    oldest first."""
    from catalyst import unrecorded

    return sorted(unrecorded.since_baseline(dep, rev), key=lambda c: c.time)


def _committed(dep: Deployment, sha: str) -> datetime | None:
    """Commit `sha`'s committer date, as `catalyst gate` reads it (`pr_gates._commit_dates`); None when git gives none."""
    from catalyst.pr_gates import _when

    return _when(_git(dep.project_root, "log", "-1", "--format=%cI", sha).strip() or None)


def message_of(dep: Deployment, sha: str) -> str:
    return _git(dep.project_root, "log", "-1", "--format=%B", sha)


def monitor(dep: Deployment, corpus, branch: str, as_user: str | None = None, fetch: bool = True) -> list[Onboarded]:
    """Onboard the source's new commits on `branch` (`branch_rev`: origin's, fetched, else the local one): each one
    adopted, its message's signals and the monitor's own findings recorded in the entry (`signals`); then record the
    warnings and breaks of every other commit there that carries some and has none recorded (`_carried_since`). Only
    for whoever `may_monitor` lets."""
    from catalyst import journal, unrecorded
    from catalyst.ids import resolve_signer

    user = resolve_signer(dep, corpus, as_user, "journal")
    why = may_monitor(dep, user)
    if why:
        raise journal.JournalError(why)
    rev = branch_rev(dep, branch, fetch)
    done = []
    status_at = None  # read from the journal once, for the first commit that needs it
    for commit in pending(dep, rev):
        message = message_of(dep, commit.sha)
        carried = parse(message)
        # judged as of when it was made, as the pull-request gate judges it: a step done after it is no break (BUG-000108)
        moment = _committed(dep, commit.sha)
        if moment is not None and status_at is None:
            from catalyst.pr_gates import StatusAt

            status_at = StatusAt(dep)
        found = findings(dep, corpus, message, commit_changes(dep, commit.sha), moment, status_at)
        signals = carried + [f for f in found if f.kind != "note" and f not in carried]
        if not any(s.kind == "note" for s in signals):
            signals.insert(0, Signal("note", "onboarded by the monitor: the commit carried no note"))
        entries = unrecorded.adopt(
            dep,
            [commit.sha],
            [f"Onboard {commit.short} ({commit.subject[:60]}), made by hand: catalyst's source monitor"],
            tier=_note_tier(dep),
            as_user=as_user,
        )
        if entries:
            _record_signals(dep, entries[-1], signals)
        done.append(Onboarded(commit.sha, commit.subject, signals, len(entries)))
    # a commit whose changes were journaled before it is never onboarded: its trailers are recorded on their own,
    # its files never adopted again (BUG-000070, fw-STRUCTURE-000036)
    order, carried_by = _carried_since(dep, rev)
    onboarded = {d.sha for d in done}
    actor = str(user.get("git_username") or user.get("name"))
    for sha, (subject, carried) in carried_by.items():
        if sha not in onboarded:
            _record_signals(dep, {"actor": actor, "commit": sha}, carried)
            done.append(Onboarded(sha, subject, carried, 0, recorded_only=True))
    return sorted(done, key=lambda d: order.get(d.sha, len(order)))


def _signalled(dep: Deployment) -> set[str]:
    """The commits a `signal` entry is recorded for."""
    from catalyst import journal

    return {str(entry.get("commit")) for _, entry, _ in journal.read(dep) if entry and entry.get("action") == "signal"}


def _carried_since(dep: Deployment, rev: str) -> tuple[dict[str, int], dict[str, tuple[str, list[Signal]]]]:
    """The commits after the baseline in the history of `rev`, oldest first (sha → position), and those whose message
    carries a warning or a break and has no `signal` entry yet (sha → subject, those signals)."""
    from catalyst import unrecorded

    if dep.standalone or unrecorded.baseline(dep) is None or unrecorded.baseline_missing(dep):
        return {}, {}
    raw = _git(dep.project_root, "log", "--reverse", "--format=%H%x1f%s%x1f%B%x1e", *unrecorded.scoped(dep, [rev]))
    order: dict[str, int] = {}
    out: dict[str, tuple[str, list[Signal]]] = {}
    known = _signalled(dep)
    for record in raw.split("\x1e"):
        parts = record.strip("\n").split("\x1f")
        if len(parts) != 3:
            continue
        sha, subject, body = parts
        order[sha] = len(order)
        carried = [sig for sig in parse(body) if sig.kind != "note"]
        if carried and sha not in known:
            out[sha] = (subject, carried)
    return order, out


def _note_tier(dep: Deployment) -> str | None:
    """The tier that needs no artifact (the module's chore)."""
    from catalyst import tiers

    return next((t.id for t in tiers.tiers_for(dep) if not t.needs_artifact), None)


def _record_signals(dep: Deployment, entry: dict, signals: list[Signal], command: str = "catalyst monitor") -> None:
    """The onboarding entry's signals, as a journal entry of their own pointing at the commit (entries are never
    rewritten): the record of what the commit carries, by the monitor or by `command`."""
    from catalyst import journal

    record = {
        "timestamp": journal.now(),
        "actor": entry.get("actor"),
        "command": command,
        "action": "signal",
        "artifact": f"commit {str(entry.get('commit', ''))[:10]}",
        "targets": sorted({s.subject for s in signals if s.subject}),
        "intent": [
            f"what commit {str(entry.get('commit', ''))[:10]} carries: " + "; ".join(s.trailer() for s in signals)
        ],
        "files": [],
        "commit": entry.get("commit"),
        "writer": f"catalyst/{journal.__version__}",
    }
    with journal.journal_lock(dep):
        record["signals"] = _numbered(dep, str(entry.get("commit") or ""), signals)
        journal.write(dep, record)


def _numbered(dep: Deployment, sha: str, signals: list[Signal]) -> list[dict]:
    """`signals` as a `signal` entry of commit `sha` records them. A signal is settled by its commit and index, its
    place in the entry: when an earlier entry of the commit holds some, these carry an `index` of their own that
    follows, so none is taken for one already settled (BUG-000105). Call it with the journal locked."""
    from catalyst import journal

    taken = [
        _index(raw, i)
        for _, entry, _ in journal.read(dep)
        if entry and entry.get("action") == "signal" and str(entry.get("commit") or "") == sha
        for i, raw in enumerate(entry.get("signals") or [])
        if isinstance(raw, dict)
    ]
    if not taken:
        return [s.as_dict() for s in signals]
    return [{**s.as_dict(), "index": n} for n, s in enumerate(signals, start=max(taken) + 1)]


def _index(raw: dict, place: int) -> int:
    """A recorded signal's index: the one it carries, else its place in its entry."""
    index = raw.get("index")
    return index if isinstance(index, int) else place


# --- what waits, and settling it -------------------------------------------------------------------------------
@dataclass
class Waiting:
    commit: str
    signal: Signal
    index: int
    recorded_by: str


def recorded(dep: Deployment) -> list[Waiting]:
    """Every warning and break the monitor recorded, and whether settled is left to `waiting`."""
    from catalyst import journal

    out = []
    for _, entry, _ in journal.read(dep):
        if not entry or entry.get("action") != "signal":
            continue
        for i, raw in enumerate(entry.get("signals") or []):
            if not isinstance(raw, dict) or raw.get("kind") not in ("warning", "break"):
                continue
            sig = Signal(str(raw["kind"]), str(raw.get("text") or ""), raw.get("subject") or None)
            out.append(Waiting(str(entry.get("commit") or ""), sig, _index(raw, i), str(entry.get("actor") or "")))
    return out


def settlements(dep: Deployment) -> dict[tuple[str, int], str]:
    """Each settled signal, (commit, index) → how it was settled (`HOW`)."""
    from catalyst import journal

    out: dict[tuple[str, int], str] = {}
    for _, entry, _ in journal.read(dep):
        if entry and entry.get("action") == "settle":
            for s in entry.get("settles") or []:
                if isinstance(s, dict):
                    out[(str(s.get("commit")), int(s.get("index", -1)))] = str(s.get("how") or "")
    return out


def settled(dep: Deployment) -> set[tuple[str, int]]:
    """The settled signals, as (commit, index)."""
    return set(settlements(dep))


#: How a break is settled for `catalyst gate`: only by a holder of the rule grant (BUG-000077). `code` says a later
#: commit brought the code back in line, which leaves the breaking commit in the pull request as it was.
GATE_SETTLES = ("rule", "dismiss")


def settled_breaks(dep: Deployment) -> dict[tuple[str, str], str]:
    """The breaks `catalyst gate` no longer fails on: (full commit SHA, gate rule id) → how a holder of the rule
    grant settled it (`GATE_SETTLES`)."""
    done = settlements(dep)
    out: dict[tuple[str, str], str] = {}
    for w in recorded(dep):
        how = done.get((w.commit, w.index))
        if w.signal.kind == "break" and w.signal.subject and how in GATE_SETTLES:
            out[(w.commit, w.signal.subject)] = how
    return out


def waiting(dep: Deployment) -> list[Waiting]:
    """The warnings and breaks nobody settled."""
    done = settled(dep)
    return [w for w in recorded(dep) if (w.commit, w.index) not in done]


HOW = ("code", "rule", "dismiss")


def _record_carried(dep: Deployment, sha: str, user: dict) -> bool:
    """Record the warnings and breaks commit `sha`'s own message carries, when nothing recorded them yet: a commit
    whose files were journaled as it was made is never onboarded by the monitor, yet its trailers are what
    `catalyst gate` reads (BUG-000077). Whether anything was recorded."""
    if any(w.commit == sha for w in recorded(dep)):
        return False
    carried = [s for s in parse(message_of(dep, sha)) if s.kind != "note"]
    if not carried:
        return False
    _record_signals(
        dep,
        {"actor": str(user.get("git_username") or user.get("name")), "commit": sha},
        carried,
        "catalyst signal settle",
    )
    return True


def _record_gated(dep: Deployment, corpus, sha: str, user: dict) -> bool:
    """Record the breaks `catalyst gate` finds in commit `sha` that nothing recorded: its message carries no trailer
    for them (no hook ran, or it saw none), so nothing else could settle what fails its pull request (BUG-000105).
    The gate itself judges the commit, so what is settled is what it reports. Whether anything was recorded."""
    from catalyst import journal, pr_gates

    _, breaches, rules = pr_gates.gate(dep.project_root, f"{sha}^!", dep, corpus, scoped=not dep.standalone)
    if rules.problems:
        raise journal.JournalError(f"the pull-request rules are malformed: {'; '.join(rules.problems)}")
    known = {w.signal.subject for w in recorded(dep) if w.commit == sha and w.signal.kind == "break"}
    found = [Signal("break", b.reason, b.rule) for b in breaches if b.rule not in known]
    if not found:
        return False
    _record_signals(
        dep,
        {"actor": str(user.get("git_username") or user.get("name")), "commit": sha},
        found,
        "catalyst signal settle",
    )
    return True


def settle(
    dep: Deployment,
    corpus,
    commit: str,
    how: str,
    intent: list[str],
    by: str | None = None,
    as_user: str | None = None,
) -> dict:
    """Settle a commit's warnings and breaks, journaled: `code` (the code was brought back in line, `by` the commit
    that did it), `rule` (a rule was amended or created, `by` its ID: needs the rule grant), `dismiss` (not a real
    break: needs the rule grant). When none waits, the ones its message carries are recorded first (`_record_carried`),
    else, for `rule` and `dismiss`, the breaks `catalyst gate` finds in it (`_record_gated`): `code` never clears a
    break for the gate, so it records none of those."""
    from catalyst import journal
    from catalyst.ids import resolve_signer

    if how not in HOW:
        raise journal.JournalError(f"--how is one of {', '.join(HOW)}")
    if not intent or not all(i.strip() for i in intent):
        raise journal.JournalError("say why (--intent)")
    user = resolve_signer(dep, corpus, as_user, "journal")
    if how in GATE_SETTLES and not holds_rule_grant(user):  # before anything is recorded
        raise journal.JournalError(
            f"{user.get('git_username')} does not hold the rule grant (cmd:rule): only a holder settles by a rule "
            "or dismisses (fw-IDENTITY-000017)"
        )
    sha = _git(dep.project_root, "rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}").strip()
    key = sha or commit  # a revision (a SHA, `HEAD`, a branch) is matched as its commit; else as a SHA prefix
    open_ = [w for w in waiting(dep) if w.commit.startswith(key)]
    if (
        not open_
        and sha
        and (_record_carried(dep, sha, user) or (how in GATE_SETTLES and _record_gated(dep, corpus, sha, user)))
    ):
        open_ = [w for w in waiting(dep) if w.commit == sha]
    if not open_:
        raise journal.JournalError(f"no warning or break waits for commit {commit}")
    entry = {
        "timestamp": journal.now(),
        "actor": str(user.get("git_username") or user.get("name")),
        "command": "catalyst signal settle",
        "action": "settle",
        "artifact": f"commit {open_[0].commit[:10]}",
        "targets": sorted({w.signal.subject for w in open_ if w.signal.subject} | ({by} if by else set())),
        "intent": intent,
        "files": [],
        "settles": [{"commit": w.commit, "index": w.index, "how": how, **({"by": by} if by else {})} for w in open_],
        "writer": f"catalyst/{journal.__version__}",
    }
    with journal.journal_lock(dep):
        journal.write(dep, entry)
    return entry


# --- phase 2: the agent review --------------------------------------------------------------------------------
#: how much of a commit's diff a review request carries
DIFF_LIMIT = 60_000
ID_RE = re.compile(
    r"`([A-Za-z][A-Za-z0-9.]*-[A-Z0-9.]*-?\d{3,6}(?:-[A-Za-z0-9]{8})?|[A-Z][A-Z0-9]*-\d{6}-[A-Za-z0-9]{8})`"
)


def relevant_rules(dep: Deployment, corpus, paths: list[str]) -> list[str]:
    """The rules the changed files serve, from their history: every journal entry that changed one of them, its
    targets — a rule, the rules an artifact targets, the rules of a domain. Retired rules are left out."""
    from catalyst import journal

    targets: set[str] = set()
    for _, entry, _ in journal.read(dep):
        if not entry:
            continue
        touched = {str(f.get("path", "")) for f in entry.get("files") or [] if isinstance(f, dict)}
        if any(t == p or t.endswith("/" + p) or t.endswith(":" + p) for t in touched for p in paths):
            targets |= {str(t) for t in entry.get("targets") or []}
    rules: set[str] = set()
    for t in targets:
        if t in corpus.rules:
            rules.add(t)
        elif t in corpus.artifacts:
            art = corpus.artifacts[t][0]
            rules |= {i for i in ID_RE.findall(str(art.get("Targets") or "")) if i in corpus.rules}
        elif t in corpus.domains:
            rules |= {r for r in corpus.rules if r.split("-")[1:2] == [t]}  # a rule's domain is in its ID
    return sorted(r for r in rules if not corpus.rules[r][0].retired)


def review_request(dep: Deployment, corpus, sha: str) -> dict:
    """What an agent reviews a source commit with (`/review-changes`): the commit, its governed changes and diff, the
    signals it already carries, and the rules its files serve with their text; with none known, the domains."""
    from catalyst import views

    full = _git(dep.project_root, "rev-parse", "--verify", f"{sha}^{{commit}}").strip()
    if not full:
        raise ValueError(f"no commit {sha} in the source")
    changes = commit_changes(dep, full)
    paths = [p for _, p in changes]
    diff = _git(dep.project_root, "show", "--format=", "--no-color", "--relative", full, "--", *paths) if paths else ""
    rules = []
    for rid in relevant_rules(dep, corpus, paths):
        shown = views.view(dep, corpus, rid)
        rules.append(
            {"id": rid, "title": shown.get("title"), "domain": shown.get("domain"), "text": shown.get("text") or ""}
        )
    return {
        "commit": full,
        "subject": _git(dep.project_root, "log", "-1", "--format=%s", full).strip(),
        "author": _git(dep.project_root, "log", "-1", "--format=%an", full).strip(),
        "changes": [{"status": s[:1], "path": p} for s, p in changes],
        "diff": diff[:DIFF_LIMIT],
        "truncated": len(diff) > DIFF_LIMIT,
        "signals": [s.as_dict() for s in parse(message_of(dep, full))],
        "rules": rules,
        "domains": [] if rules else sorted(corpus.domains),
    }


def add(
    dep: Deployment,
    corpus,
    sha: str,
    kind: str,
    text: str,
    subject: str | None = None,
    as_user: str | None = None,
) -> dict:
    """Record one warning or break found for a source commit after it was made (the agent review), journaled as a
    `signal` entry; only for whoever monitors the source (`may_monitor`)."""
    from catalyst import journal
    from catalyst.ids import resolve_signer

    if kind not in ("warning", "break"):
        raise journal.JournalError("--kind is warning or break")
    if not text.strip():
        raise journal.JournalError("--text says what the change breaks or threatens")
    full = _git(dep.project_root, "rev-parse", "--verify", f"{sha}^{{commit}}").strip()
    if not full:
        raise journal.JournalError(f"no commit {sha} in the source")
    user = resolve_signer(dep, corpus, as_user, "journal")
    why = may_monitor(dep, user)
    if why:
        raise journal.JournalError(why)
    sig = Signal(kind, text.strip(), subject or None)
    entry = {
        "timestamp": journal.now(),
        "actor": str(user.get("git_username") or user.get("name")),
        "command": "/review-changes",
        "action": "signal",
        "artifact": f"commit {full[:10]}",
        "targets": [subject] if subject else [],
        "intent": [f"review of commit {full[:10]}: {sig.trailer()}"],
        "files": [],
        "commit": full,
        "writer": f"catalyst/{journal.__version__}",
    }
    with journal.journal_lock(dep):
        entry["signals"] = _numbered(dep, full, [sig])
        journal.write(dep, entry)
    return entry


# --- phase 2: telling the others -------------------------------------------------------------------------------
def incoming(dep: Deployment) -> dict | None:
    """What the shared criterion has that this one lacks, as last fetched: how many commits, the rules created,
    amended or retired (`/rule` entries) and the signals settled in them. None when there is nothing to bring in."""
    import json as _json

    from catalyst import criterion

    wc = dep.root
    branch = criterion.shared_branch(dep)
    if not _git(wc, "rev-parse", "-q", "--verify", f"origin/{branch}").strip():
        return None
    behind = _git(wc, "rev-list", "--count", f"HEAD..origin/{branch}").strip()
    if not behind or behind == "0":
        return None
    # the journal lines origin has and the merge base lacks, zipped shards included (fw-STRUCTURE-000040)
    base = _git(wc, "merge-base", "HEAD", f"origin/{branch}").strip()
    theirs = criterion.facts_at(wc, f"origin/{branch}").journal
    added = sorted(theirs - (criterion.facts_at(wc, base).journal if base else set()))
    rules: dict[str, str] = {}
    settled_commits: set[str] = set()
    for line in added:
        try:
            entry = _json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        if entry.get("command") == "/rule":
            for t in entry.get("targets") or []:
                rules[str(t)] = {"create": "created", "retire": "retired"}.get(str(entry.get("action")), "amended")
        if entry.get("action") == "settle":
            settled_commits |= {str(s.get("commit"))[:10] for s in entry.get("settles") or [] if isinstance(s, dict)}
    return {
        "behind": int(behind),
        "branch": branch,
        "rules": [{"id": r, "change": c} for r, c in sorted(rules.items())],
        "settled": sorted(settled_commits),
    }
