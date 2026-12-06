"""Pull requests as gates (design 35 §4, fw-STRUCTURE-000031, REQ-000125 Requirements 6 and 7).

The rules come from two places, and the kernel names no type or status in either (L9):

- each installed module's defaults, its `module.yaml`'s `pull_requests:` (as it declares its `tiers:`), read from
  the installed module at each use, so a sync brings a module's new defaults;
- the project's own changes, the `pull_requests` section of `IAM/gates.json`: a rule with a default's `id`
  replaces it, a rule with a new `id` is added, and `off` lists the defaults the project turns off. Only what the
  project changed is stored, so its changes survive every sync.

Two lists of rules:

- `block` (gate (iii)): what fails a product pull request. A rule's `check` is `cites` (every commit cites an
  artifact or rule ID, or is marked as a tier that needs none: `catalyst trace`), or `cited-state` (no artifact a
  commit cites is, for one of the rule's `types`, in one of its `states`);
- `propose` (gate (ii)): what a merge proposes for each artifact its commits cite: an artifact of `type` moves
  `to` a state, once its owner confirms it (L4).

`catalyst gate <range>` applies the block rules to a range of commits and names each commit and each rule it
breaks; `catalyst gate --rules` lists the rules in force and where each comes from.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime

from catalyst.corpus import Corpus
from catalyst.deployment import Deployment

#: The `check`s a block rule may name, and what each needs besides its `id`.
CHECKS = {"cites": (), "cited-state": ("states",)}
#: A rule's id, as a gate's.
RULE_ID = re.compile(r"^[a-z][a-z0-9-]{0,40}$")
#: What the project's section may hold.
SECTION_KEYS = ("block", "propose", "off")
BLOCK_KEYS = ("id", "check", "types", "states")
PROPOSE_KEYS = ("id", "type", "to")
PROJECT = "project"


@dataclass(frozen=True)
class BlockRule:
    """What fails a merge: `check` over the commits, limited to artifacts of `types` (all when empty) in `states`
    for `cited-state`. `source` is `module:<id>` or `project`."""

    id: str
    check: str
    source: str
    types: tuple[str, ...] = ()
    states: tuple[str, ...] = ()

    def describe(self) -> str:
        """One line: the rule and where it comes from."""
        if self.check == "cites":
            what = "every commit cites an artifact or rule ID, or is marked as a tier that needs none"
        else:
            kinds = ", ".join(self.types) if self.types else "any type"
            what = f"no cited artifact ({kinds}) is {' or '.join(self.states)}"
        return f"{self.id}: {what} ({self.source})"


@dataclass(frozen=True)
class ProposeRule:
    """What a merge proposes: each cited artifact of `type` moves `to` that state, once its owner confirms it."""

    id: str
    type: str
    to: str
    source: str

    def describe(self) -> str:
        """One line: the rule and where it comes from."""
        return f"{self.id}: a merge proposes {self.type} → {self.to}, for its owner to confirm ({self.source})"


@dataclass
class Rules:
    """The rules in force, and what is wrong with any declaration (an empty `problems` means all are usable)."""

    block: list[BlockRule] = field(default_factory=list)
    propose: list[ProposeRule] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Breach:
    """A commit that breaks a block rule, and why. `acknowledged`: the commit's `Catalyst-Ack:` reason, if any;
    `settled`: how a holder of the rule grant settled the break (`catalyst signal settle`), if they did. Only an
    unsettled breach fails the gate: an acknowledgement alone does not (BUG-000077)."""

    sha: str
    subject: str
    rule: str
    reason: str
    acknowledged: str | None = None
    settled: str | None = None

    @property
    def fails(self) -> bool:
        """Whether this breach fails the gate."""
        return self.settled is None


# --- reading the rules --------------------------------------------------------------------------------------------
def _modules(dep: Deployment) -> list:
    one = getattr(dep, "module", None)
    alone = [one] if one is not None else []
    return list(getattr(dep, "installed", lambda: alone)())


def _section(dep: Deployment) -> tuple[dict, list[str]]:
    """The project's `pull_requests` section of `IAM/gates.json` ({} when none), and what is wrong with its shape."""
    from catalyst.gates import GATES

    path = dep.root / GATES
    if not path.is_file():
        return {}, []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}, []  # `gates.problems` reports a file that is not JSON
    section = data.get("pull_requests") if isinstance(data, dict) else None
    if section is None:
        return {}, []
    where = f"{GATES.as_posix()} pull_requests"
    if not isinstance(section, dict):
        return {}, [f"{where}: an object is expected"]
    extra = sorted(set(section) - set(SECTION_KEYS))
    out = [f"{where}: no {', '.join(extra)} (only {', '.join(SECTION_KEYS)})"] if extra else []
    return section, out


def _strings(value) -> tuple[str, ...] | None:
    if value is None:
        return ()
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return tuple(value)
    return None


def _block(raw, source: str, where: str, dep: Deployment) -> tuple[BlockRule | None, list[str]]:
    if not isinstance(raw, dict):
        return None, [f"{where}: a rule is an object"]
    out = [f"{where}: no `{k}`" for k in sorted(set(raw) - set(BLOCK_KEYS))]
    rid, check = raw.get("id"), raw.get("check")
    if not isinstance(rid, str) or not RULE_ID.match(rid):
        return None, [*out, f"{where}: `id` is a lowercase name (letters, digits, dashes)"]
    where = f"{where} {rid}"
    if check not in CHECKS:
        return None, [*out, f"{where}: `check` is one of {', '.join(CHECKS)}"]
    types, states = _strings(raw.get("types")), _strings(raw.get("states"))
    if types is None or states is None:
        return None, [*out, f"{where}: `types` and `states` are lists of names"]
    if check == "cites" and (types or states):
        out.append(f"{where}: a `cites` rule takes no `types` or `states`")
    if check == "cited-state":
        if not states:
            out.append(f"{where}: a `cited-state` rule names its `states`")
        unknown = [t for t in types if t not in dep.etds]
        if unknown:
            out.append(f"{where}: type(s) {', '.join(unknown)} not declared")
        known = {s for t in (types or tuple(dep.etds)) if t in dep.etds for s in dep.etds[t].workflow.states}
        stray = [s for s in states if s not in known]
        if stray and not unknown:
            out.append(f"{where}: {', '.join(stray)} is not a state of {', '.join(types) or 'any type'}")
    return BlockRule(rid, str(check), source, types, states), out


def _propose(raw, source: str, where: str, dep: Deployment) -> tuple[ProposeRule | None, list[str]]:
    if not isinstance(raw, dict):
        return None, [f"{where}: a rule is an object"]
    out = [f"{where}: no `{k}`" for k in sorted(set(raw) - set(PROPOSE_KEYS))]
    rid = raw.get("id")
    if not isinstance(rid, str) or not RULE_ID.match(rid):
        return None, [*out, f"{where}: `id` is a lowercase name (letters, digits, dashes)"]
    where = f"{where} {rid}"
    prefix, to = raw.get("type"), raw.get("to")
    etd = dep.etds.get(str(prefix))
    if etd is None:
        return None, [*out, f"{where}: type {prefix!r} is not declared"]
    if to not in etd.workflow.states:
        out.append(f"{where}: {to!r} is not a {etd.name} state ({', '.join(etd.workflow.states)})")
    return ProposeRule(rid, str(prefix), str(to), source), out


def rules(dep: Deployment) -> Rules:
    """The rules in force: the installed modules' defaults, in install order, overlaid by the project's section."""
    out = Rules()
    block: dict[str, BlockRule] = {}
    propose: dict[str, ProposeRule] = {}
    for module in _modules(dep):
        declared = getattr(module, "pull_requests", None) or {}
        source = f"module:{module.id}"
        for kind, into, read in (("block", block, _block), ("propose", propose, _propose)):
            for i, raw in enumerate(declared.get(kind) or []):
                rule, found = read(raw, source, f"module {module.id} pull_requests.{kind}[{i + 1}]", dep)
                out.problems += found
                if rule is not None:
                    into.setdefault(rule.id, rule)  # two modules, one id: the first one's
    defaults = set(block) | set(propose)
    section, found = _section(dep)
    out.problems += found
    from catalyst.gates import GATES

    for kind, into, read in (("block", block, _block), ("propose", propose, _propose)):
        listed = section.get(kind) or []
        if not isinstance(listed, list):
            out.problems.append(f"{GATES.as_posix()} pull_requests.{kind}: a list is expected")
            continue
        seen: set[str] = set()
        for i, raw in enumerate(listed):
            rule, found = read(raw, PROJECT, f"{GATES.as_posix()} pull_requests.{kind}[{i + 1}]", dep)
            out.problems += found
            if rule is None:
                continue
            if rule.id in seen:
                out.problems.append(f"{GATES.as_posix()} pull_requests.{kind}: `id` {rule.id} is declared twice")
            seen.add(rule.id)
            into[rule.id] = rule  # replaces a default with its id
    off = _strings(section.get("off"))
    if off is None:
        out.problems.append(f"{GATES.as_posix()} pull_requests.off: a list of rule ids")
        off = ()
    for rid in off:
        if rid not in defaults:
            out.problems.append(f"{GATES.as_posix()} pull_requests.off: {rid} is no module's default rule")
        block.pop(rid, None)
        propose.pop(rid, None)
    out.block, out.propose = list(block.values()), list(propose.values())
    return out


def problems(dep: Deployment) -> list[str]:
    """What is wrong with the pull-request rules, one line each (`check` reports them as errors)."""
    return rules(dep).problems


# --- gate (iii): the block rules over a range of commits ----------------------------------------------------------
def _artifact(corpus: Corpus, token: str, all_ids: set[str]):
    """The artifact a cited token names (in full, or its short form when exactly one full ID matches), else None."""
    if token in corpus.artifacts:
        return corpus.artifacts[token][0]
    matches = [i for i in all_ids if i.startswith(token + "-") and i in corpus.artifacts]
    return corpus.artifacts[matches[0]][0] if len(matches) == 1 else None


STATUS_ROW = re.compile(r"^\| \*\*Status\*\* \| (.*?) \|\s*$", re.M)


def status_in(text: str) -> str | None:
    """The Status an artifact file's text holds (without code marks), else None."""
    m = STATUS_ROW.search(text)
    return m.group(1).strip().strip("`").strip() if m else None


def _when(value: str | None) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


class StatusAt:
    """Each artifact's Status as it was at a moment, read from the journal (L1: every change is journaled when it
    is made): the version its last entry at or before that moment wrote. An artifact the journal holds no version
    of by then has none, and is never judged on its current state: a commit is judged by what it cited when it
    was made, so a pull request is not failed by an artifact closed after its commits."""

    def __init__(self, dep: Deployment, blob=None):
        from catalyst import history, journal

        self._fetch = blob or history.git_blob(dep)
        self._timeline: dict[str, list[tuple[datetime, str | None]]] = {}
        for _, entry, _ in journal.read(dep):
            moment = _when((entry or {}).get("timestamp"))
            if moment is None:
                continue
            for f in entry.get("files") or []:
                if isinstance(f, dict) and isinstance(f.get("path"), str):
                    self._timeline.setdefault(f["path"], []).append((moment, f.get("after")))
        self._dep, self._texts = dep, {}

    def status(self, art, moment: datetime) -> str | None:
        """`art`'s Status at `moment`, else None."""
        from catalyst import journal

        path = journal.WC + art.file.relative_to(self._dep.root).as_posix()
        versions = [after for when, after in self._timeline.get(path, []) if when <= moment]
        if not versions or versions[-1] is None:
            return None  # not written yet then, or deleted
        sha = versions[-1]
        if sha not in self._texts:
            data = self._fetch(sha)
            self._texts[sha] = data.decode("utf-8", "replace") if data is not None else None
        text = self._texts[sha]
        return status_in(text) if text is not None else None


def breaches(
    dep: Deployment,
    corpus: Corpus,
    message: str,
    rules_in_force: list[BlockRule],
    moment: datetime | None = None,
    status_at: StatusAt | None = None,
) -> list[tuple[str, str]]:
    """(rule id, why) for each block rule one commit message breaks. A `cited-state` rule judges each cited
    artifact by its Status at `moment` (the commit's date, `status_at`); without them, by its Status now."""
    from catalyst.tiers import commit_prefixes, prefix_re
    from catalyst.trace import check_message, cited

    out = []
    prefixes = commit_prefixes(dep)
    first = next((line for line in message.splitlines() if line.strip() and not line.startswith("#")), "")
    marked = bool(first) and prefix_re(prefixes).match(first) is not None
    all_ids = corpus.all_ids()
    for rule in rules_in_force:
        if rule.check == "cites":
            reason = check_message(message, corpus, prefixes)
            if reason:
                out.append((rule.id, reason))
        elif rule.check == "cited-state" and not marked:
            seen: set[str] = set()
            for token in dict.fromkeys(cited(message)):
                art = _artifact(corpus, token, all_ids)
                if art is None or art.id in seen or (rule.types and art.prefix not in rule.types):
                    continue
                seen.add(art.id)  # an artifact cited in full and by its short ID is one breach
                if moment is not None and status_at is not None:
                    state = status_at.status(art, moment)
                    then = f" when the commit was made ({moment.isoformat(timespec='seconds')})"
                else:
                    state, then = status_in(art.file.read_text(encoding="utf-8")), ""
                if state in rule.states:
                    out.append((rule.id, f"cites {art.id}, which was {state}{then}"))
    return out


def gate(
    repo, rev_range: str, dep: Deployment, corpus: Corpus, scoped: bool = False
) -> tuple[int, list[Breach], Rules]:
    """Apply the block rules to each non-merge commit of `rev_range` in `repo`: (commits checked, the breaches, the
    rules); a breach a holder of the rule grant settled is kept, marked, and does not fail (`Breach.fails`). `scoped`: only commits that change a file this deployment governs, or none (fw-STRUCTURE-000017)."""
    from catalyst import proc, signals
    from catalyst.scope import governs
    from catalyst.trace import changed_files, commits

    found = rules(dep)
    if found.problems:
        return 0, [], found
    files: dict[str, list[str]] = changed_files(repo, rev_range) if scoped else {}
    prefix = ""
    if scoped:
        prefix = proc.git(repo, "rev-parse", "--show-prefix").stdout.strip()
    dates = _commit_dates(repo, rev_range)
    status_at = StatusAt(dep) if any(r.check == "cited-state" for r in found.block) else None
    settled = signals.settled_breaks(dep)
    checked, out = 0, []
    for sha, parents, body in commits(repo, rev_range):
        if len(parents) > 1:
            continue  # a merge carries its parents' commits, each checked on its own
        if scoped and files.get(sha):
            mine = [f[len(prefix) :] for f in files[sha] if f.startswith(prefix)]
            if not any(governs(repo, f) for f in mine):
                continue
        checked += 1
        subject = body.splitlines()[0] if body else ""
        broken = breaches(dep, corpus, body, found.block, dates.get(sha), status_at)
        ack = signals.acknowledged(body)
        out += [Breach(sha[:10], subject, rid, why, ack, settled.get((sha, rid))) for rid, why in broken]
    return checked, out, found


def _commit_dates(repo, rev_range: str) -> dict[str, datetime]:
    """Each commit's committer date: when it was made where it was made (a rebase or amend makes it anew)."""
    from catalyst import proc
    from catalyst.journal import revisions

    res = proc.git(repo, "log", "--format=%H%x00%cI", *revisions([rev_range]))
    out = {}
    for line in res.stdout.splitlines():
        sha, _, when = line.partition("\x00")
        moment = _when(when)
        if moment is not None:
            out[sha] = moment
    return out


# --- the gate as a required check (REQ-000125 Requirement 6) ------------------------------------------------------
#: The status check a product's CI reports `catalyst gate` under, and that `protect` makes required.
GATE_CHECK = "catalyst-gate"


def _product_provider(dep: Deployment):
    from catalyst import proc, providers

    url = proc.git(dep.project_root, "remote", "get-url", "origin").stdout.strip()
    if not url:
        raise providers.ProviderError("the product repository has no `origin` remote")
    provider = providers.for_side(dep.pointer, "product", url)
    provider.require(providers.BRANCH_PROTECTION)
    return provider, url


def protect(dep: Deployment, branch: str | None, apply: bool, check: str = GATE_CHECK, up_to_date: bool = False) -> str:
    """Make `check` a required status check on the product's `branch` (its main one by default), through the
    product repository's provider: pull requests required, the check required. With `up_to_date`, a pull
    request's branch must also hold the protected branch's tip (GitHub's strict mode); off by default, since a
    development branch that never takes main's merges back would otherwise be out of date on every pull request
    (BUG-000076). Without `apply`, what it would do (L3). A provider that cannot protect a branch is said, never
    skipped; catalyst writes no CI job into the project (L5): the project's CI must report `check` itself."""
    from catalyst import pr_merges

    provider, url = _product_provider(dep)
    target = branch or pr_merges.default_branch(dep.project_root).removeprefix("origin/")
    if target == "HEAD":
        target = proc_branch(dep)
    if not apply:
        branches = (
            "a pull request's branch must hold its tip (--up-to-date)"
            if up_to_date
            else "a pull request's branch need not hold its tip (--up-to-date to require it)"
        )
        return (
            f"protect the product's {target} on {provider.name} ({url}): would "
            f"{provider.protection_plan(target, check, up_to_date)}\n{branches}"
            f"\nits CI must report the status check {check!r} (`catalyst gate <base>..<head>`), or every pull "
            "request waits on it\n(re-run with --yes to apply)"
        )
    return provider.protect(target, check, up_to_date)


def proc_branch(dep: Deployment) -> str:
    """The product repository's current branch."""
    from catalyst import proc

    return proc.git(dep.project_root, "symbolic-ref", "-q", "--short", "HEAD").stdout.strip() or "main"
