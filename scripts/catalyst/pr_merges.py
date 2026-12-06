"""Gate (ii) of design 35 §4 (fw-STRUCTURE-000031, REQ-000125 Requirement 5): a merged product pull request proposes,
for each artifact its commits cite, the move its `propose` rules give; the artifact's owner confirms or declines it.

Merges are read from the product's branch history, which every provider has: each merge commit on the branch's
first-parent line after the deployment's baseline (`journal_since`), its own commits being `<merge>^1..<merge>^2`.
A squash or rebase merge leaves no merge commit: on request (`catalyst gate --proposals --from-provider`), the
product repository's provider lists the pull requests merged into the branch, each with its commits and the commit
it landed as. The inbox and `check` never call the provider: they read the history alone.

Nothing here moves anything (L4). A proposal is settled by its owner:

- confirmed with `catalyst status set <id> <to>`, signed by them; once the artifact is in that state, or closed, the
  merge proposes nothing more for it;
- declined with `catalyst gate --decline <merge> <id>`: a journal entry naming the merge and the rule (`merge`,
  `merge_rule`, `merge_decision: declined`), after which that merge never proposes that move again.
"""

from __future__ import annotations

from dataclasses import dataclass

from catalyst import proc
from catalyst.corpus import Corpus
from catalyst.deployment import Deployment

#: The `merge_decision` a declined proposal's journal entry records.
DECLINED = "declined"
#: The command a decline is journaled under.
DECLINE_COMMAND = "catalyst gate --decline"


class MergeError(Exception):
    """A merge or branch that cannot be read, or a decline that names no proposal."""


@dataclass(frozen=True)
class Proposal:
    """A move a merge proposes: `artifact` from `status` `to` a state, by `rule`, for `owner` to settle."""

    merge: str
    subject: str
    artifact: str
    type: str
    status: str
    to: str
    rule: str
    owner: str | None

    @property
    def short(self) -> str:
        """The merge's sha, abbreviated."""
        return self.merge[:10]

    def settle(self) -> list[str]:
        """The commands that settle it: confirm, or decline."""
        return [
            f"catalyst status set {self.artifact} {self.to} --intent <why>",
            f"catalyst gate --decline {self.short} {self.artifact} --intent <why>",
        ]


def default_branch(repo) -> str:
    """The product's main branch: the remote's default (`origin/HEAD`), else `main` or `master`, else HEAD."""
    found = proc.git(repo, "symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD").stdout.strip()
    if found:
        return found
    for name in ("main", "master"):
        if proc.git(repo, "rev-parse", "-q", "--verify", f"refs/heads/{name}").returncode == 0:
            return name
    return "HEAD"


def merges(repo, branch: str, since: str | None) -> list[tuple[str, str, list[str]]]:
    """(merge sha, subject, its own commits' messages) for each merge commit on `branch`'s first-parent line after
    `since` ("" for the whole history; None reads nothing, as `unrecorded` does without a baseline), oldest first.

    One `git log` reads the range; the graph is walked here. Along the first-parent line, oldest first, a merge's
    own commits are those its second parent reaches that the line had not integrated yet."""
    if since is None:
        return []
    span = f"{since}..{branch}" if since else branch
    res = proc.git(repo, "log", "--format=%H%x00%P%x00%B%x1e", span)
    if res.returncode != 0:
        raise MergeError(res.stderr.strip() or f"cannot read the merges of {span}")
    parents: dict[str, list[str]] = {}
    bodies: dict[str, str] = {}
    for raw in res.stdout.split("\x1e"):
        record = raw.strip("\n")
        if not record:
            continue
        sha, ps, body = record.split("\x00", 2)
        parents[sha], bodies[sha] = ps.split(), body.strip()
    tip = proc.git(repo, "rev-parse", "--verify", "-q", f"{branch}^{{commit}}").stdout.strip()
    line = []
    while tip in parents:  # the first-parent line, newest first, down to the range's start
        line.append(tip)
        tip = parents[tip][0] if parents[tip] else ""
    integrated: set[str] = set()
    out = []
    for sha in reversed(line):
        if len(parents[sha]) > 1:
            own, stack = [], [parents[sha][1]]
            while stack:
                c = stack.pop()
                if c in integrated or c not in parents:
                    continue  # on the line already, or before the range
                integrated.add(c)
                if len(parents[c]) < 2:
                    own.append(bodies[c])
                stack.extend(parents[c])
            out.append((sha, bodies[sha].splitlines()[0] if bodies[sha] else "", [m for m in own if m]))
        integrated.add(sha)
    return out


def declined(dep: Deployment) -> set[tuple[str, str, str]]:
    """(merge sha, artifact, rule) of every proposal its owner declined, from the journal."""
    from catalyst import journal

    out = set()
    for _, entry, _ in journal.read(dep):
        if entry and entry.get("merge_decision") == DECLINED and entry.get("merge"):
            out.add((str(entry["merge"]), str(entry.get("artifact")), str(entry.get("merge_rule"))))
    return out


def owner_of(art) -> str | None:
    """Who settles a proposal about `art`: its Assignee, else who signed it."""
    for name in ("Assignee", "Signed-off-by"):
        value = (art.get(name) or "").strip().strip("`").strip()
        if value and not value.startswith("*("):
            return value
    return None


def proposals(dep: Deployment, corpus: Corpus, branch: str | None = None, provider=None) -> list[Proposal]:
    """Every move a merge on `branch` (the main branch by default) proposes and nobody has settled yet. With
    `provider` (the product repository's), the pull requests it lists as merged into that branch count too: a
    squash or rebase merge leaves no merge commit, and only the provider knows its commits. One already in the
    history is counted once; one that landed before the baseline, or whose commit this clone lacks, is left out."""
    from catalyst import pr_gates, unrecorded
    from catalyst.trace import cited

    if dep.standalone:
        return []
    found = pr_gates.rules(dep)
    if found.problems or not found.propose:
        return []
    repo = dep.project_root
    if proc.git(repo, "rev-parse", "-q", "--verify", "HEAD").returncode != 0:
        return []  # no commits yet
    since = unrecorded.baseline(dep)
    if since is not None and unrecorded.baseline_missing(dep):
        return []  # a shallow clone without the baseline: nothing can be read from it
    target = branch or default_branch(repo)
    landed = merges(repo, target, since)
    if provider is not None and since is not None:
        known = {sha for sha, _, _ in landed}
        for m in reversed(provider.merged_pull_requests(target.removeprefix("origin/"))):
            if m.merge in known or not _after(repo, since, m.merge):
                continue
            landed.append((m.merge, f"{m.title} (#{m.number})", list(m.messages)))
    settled_by_owner = declined(dep)
    all_ids = corpus.all_ids()
    out, seen = [], set()
    for sha, subject, messages in landed:
        for message in messages:
            for token in cited(message):
                art = pr_gates._artifact(corpus, token, all_ids)
                if art is None:
                    continue
                for rule in found.propose:
                    key = (sha, art.id, rule.id)
                    if art.prefix != rule.type or key in seen or key in settled_by_owner:
                        continue
                    seen.add(key)
                    status = pr_gates.status_in(art.file.read_text(encoding="utf-8")) or ""
                    etd = dep.etds.get(art.prefix)
                    closed = set(etd.workflow.closed_states) if etd else set()
                    if status == rule.to or status in closed:
                        continue  # confirmed already, or closed some other way
                    out.append(Proposal(sha, subject, art.id, art.prefix, status, rule.to, rule.id, owner_of(art)))
    return out


def _after(repo, since: str, sha: str) -> bool:
    """Whether commit `sha` is in this clone and came after the baseline `since` ("" : the whole history)."""
    if proc.git(repo, "cat-file", "-e", f"{sha}^{{commit}}").returncode != 0:
        return False  # not fetched: what it changed cannot be read here
    if not since:
        return True
    return proc.git(repo, "merge-base", "--is-ancestor", since, sha).returncode == 0 and sha != since


def product_provider(dep: Deployment):
    """The product repository's provider (`origin`'s), for reading its merged pull requests."""
    from catalyst import providers

    url = proc.git(dep.project_root, "remote", "get-url", "origin").stdout.strip()
    if not url:
        raise providers.ProviderError("the product repository has no `origin` remote")
    provider = providers.for_side(dep.pointer, "product", url)
    provider.require(providers.PULL_REQUESTS)
    return provider


def find(
    dep: Deployment, corpus: Corpus, merge: str, artifact: str, branch: str | None = None, provider=None
) -> Proposal:
    """The open proposal of `merge` (a sha or its prefix) about `artifact` (a full or short ID)."""
    for p in proposals(dep, corpus, branch, provider):
        if p.merge.startswith(merge) and (p.artifact == artifact or p.artifact.startswith(artifact + "-")):
            return p
    raise MergeError(f"merge {merge} proposes nothing open about {artifact}")


def is_owner(signer: dict, proposal: Proposal) -> bool:
    """Whether `signer` (a verified identity) is the proposal's owner; a proposal naming no owner is anyone's."""
    if not proposal.owner:
        return True
    want = proposal.owner.strip().lower()
    return want in {str(signer.get(k, "")).strip().lower() for k in ("name", "git_username", "userid", "username")}


def decline(dep: Deployment, corpus: Corpus, proposal: Proposal, signer: dict, intent: list[str]) -> dict:
    """Journal the owner's decline of `proposal` (L4: a person decides, signed by them): an entry on the artifact's
    file naming the merge, the rule and the decision, after which that merge never proposes that move again."""
    from catalyst import journal

    if not is_owner(signer, proposal):
        raise MergeError(f"{proposal.artifact}'s owner is {proposal.owner}: only they confirm or decline its move")
    art = corpus.artifacts[proposal.artifact][0]
    return journal.append(
        dep,
        journal.AppendRequest(
            command=DECLINE_COMMAND,
            action="update",
            artifact=proposal.artifact,
            targets=[proposal.artifact],
            intent=intent,
            files=[str(art.file)],
            actor=str(signer.get("git_username") or signer.get("name")),
            allow_unchanged=True,
            extra={"merge": proposal.merge, "merge_rule": proposal.rule, "merge_decision": DECLINED},
        ),
    )
