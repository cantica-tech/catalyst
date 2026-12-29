"""`catalyst inbox` (roadmap R5.7): what waits for a person, each item with
its evidence and the commands that settle it.

Seven sources, each of which already has a verb that settles it:

- commits made outside catalyst whose changes the journal does not record
  (`catalyst journal adopt`, or a revert);
- changed or new project files not journaled yet (`catalyst journal
  append`, or the change discarded);
- reconciliation cases that are not closed (`catalyst reconcile`), a
  proposal apart from a dispute (design 26);
- analyses in their deciding phase (`catalyst analysis decide`);
- gated changes waiting for their approvals, a gated rule's text or an
  entity one move away from a gated state (`catalyst approve`; design 25);
- open entities past their type's due date, with the role a governing
  workflow escalates to (`catalyst status set`, or a new date; W2);
- moves a merged product pull request proposes, for each artifact its
  commits cite, by the pull-request gate rules, each for the artifact's
  owner (`catalyst status set`, or `catalyst gate --decline`; design 35
  §4, gate ii).

The inbox lists; it settles nothing and proposes no decision. A bare working
copy or a served criterion has no project history, so it lists the cases
and the analyses only.
"""

from __future__ import annotations

from typing import Any

from catalyst import analysis, gates, proposals, unrecorded
from catalyst.corpus import Corpus
from catalyst.deployment import Deployment

KINDS = (
    "unrecorded-commit",
    "unrecorded-change",
    "reconciliation",
    "analysis",
    "approval",
    "proposal",
    "overdue",
    "merge-proposal",
    "commit-warning",
    "commit-break",
    "criterion-behind",
)
RECONCILIATION = "RECON"
DECISIONS = ("accept", "accept-with-edits", "reject", "propose")


def _item(kind: str, item_id: str, title: str, evidence: dict, settle: list[str]) -> dict:
    return {"kind": kind, "id": item_id, "title": title, "evidence": evidence, "settle": settle}


def inbox(
    dep: Deployment, corpus: Corpus, grants: list[str] | None = None, reader: dict[str, Any] | None = None
) -> dict:
    """`{items, counts}`: every item waiting, by kind in `KINDS` order. With `grants` (the reader's, when known), the
    commit-warnings and commit-breaks are listed only for a holder of the rule grant (fw-STRUCTURE-000036).
    With `reader` (their role ids, `held`, and `names`), a proposal says whether it is theirs to decide (`yours`), and
    those that are come first."""
    from catalyst import signals
    from catalyst.check import unrecorded_changes

    items = []
    for c in unrecorded.since_baseline(dep):
        evidence = {
            "commit": c.sha,
            "author": c.author,
            "files": [{"path": p, "before": b, "after": a} for p, b, a in c.changes],
        }
        settle = (
            ["catalyst monitor (a Criterion Admin, an Admin, or the jōshi, onboards it)"]
            if c.noted
            else [f"catalyst journal adopt {c.short} --intent <why>", f"git revert {c.short}"]
        )
        items.append(_item(KINDS[0], c.short, c.subject, evidence, settle))
    for path in unrecorded_changes(dep):
        settle = [f"catalyst journal append --file {path} --intent <why> …", "discard the change"]
        items.append(_item(KINDS[1], path, "changed in the project, not in the journal", {"path": path}, settle))
    closed = set(dep.etds[RECONCILIATION].workflow.closed_states) if RECONCILIATION in dep.etds else set()
    for art in corpus.by_prefix.get(RECONCILIATION, []):
        status = (art.get("Status") or "").strip().strip("`")
        if status in closed or status == "Closed":
            continue
        evidence = {"status": status, "entity": (art.get("Entity") or "").strip().strip("`") or None}
        if proposals.is_proposal(art):
            p = proposals.info(dep, corpus, art)
            evidence.update({k: p[k] for k in ("path", "base", "proposed", "author")})
            if decided := proposals.decided_by(dep, corpus, art):
                evidence["decided_by"] = decided
                if reader is not None:
                    said = proposals.ruling(dep, corpus, art, reader["held"])
                    evidence["yours"] = said.decided == said.covered() and p["author"] not in reader["names"]
            settle = [
                f"catalyst reconcile {art.id} accept",
                f"catalyst reconcile {art.id} accept-with-edits --from <file>",
                f"catalyst reconcile {art.id} reject",
                f"catalyst reconcile {art.id} propose --from <file>",
            ]
            items.append(_item(KINDS[5], art.id, art.title, evidence, settle))
            continue
        settle = [f"catalyst reconcile {art.id} {d}" for d in DECISIONS]
        items.append(_item(KINDS[2], art.id, art.title, evidence, settle))
    for art in corpus.by_prefix.get(analysis.PREFIX, []):
        if analysis.phase(art) != "Deciding":
            continue
        evidence = {"status": "Deciding", "scope": (art.get("Scope") or "").strip() or None}
        items.append(_item(KINDS[3], art.id, art.title, evidence, [f"catalyst analysis decide {art.id} …"]))
    for w in gates.waiting(dep, corpus):
        what = (
            f"the rules of {w['covers']['rules']['domain']}"
            if "rules" in w["covers"]
            else f"entering {w['covers']['to']}"
        )
        title = f"{w['missing']} of {w['approvals']} approval(s) from {w['role']} missing ({what})"
        evidence = {k: w[k] for k in ("gate", "role", "approvals", "counted", "missing", "version")}
        items.append(_item(KINDS[4], w["id"], title, evidence, [f"catalyst approve {w['id']} --gate {w['gate']}"]))
    from catalyst import workflows

    for o in workflows.overdue(dep, corpus):
        evidence = {k: o[k] for k in ("status", "field", "due", "days", "escalate_to")}
        title = f"{o['title']}: due {o['due']}, {o['days']} day(s) over"
        settle = [f"catalyst status set {o['id']} <state> --intent <why>", f"a new `{o['field']}`, journaled"]
        items.append(_item(KINDS[6], o["id"], title, evidence, settle))
    from catalyst import pr_merges

    try:
        moves = pr_merges.proposals(dep, corpus)
    except pr_merges.MergeError:
        moves = []  # a branch that cannot be read proposes nothing; `catalyst gate --proposals` says why
    for m in moves:
        evidence = {
            "merge": m.merge,
            "subject": m.subject,
            "status": m.status,
            "to": m.to,
            "rule": m.rule,
            "owner": m.owner,
        }
        title = f"merge {m.short} proposes {m.status or '?'} → {m.to} ({m.subject[:60]})"
        items.append(_item(KINDS[7], m.artifact, title, evidence, m.settle()))
    if grants is None or signals.holds_rule_grant({"grants": grants}):
        for w in signals.waiting(dep):
            kind = KINDS[8] if w.signal.kind == "warning" else KINDS[9]
            evidence = {"commit": w.commit, "index": w.index, **w.signal.as_dict(), "recorded_by": w.recorded_by}
            title = f"{w.commit[:10]}: {w.signal.subject + ' ' if w.signal.subject else ''}{w.signal.text}"
            settle = [
                f"change the code, then catalyst signal settle {w.commit[:10]} --how code --by <commit> --intent <why>",
                f"amend or create the rule (/rule), then catalyst signal settle {w.commit[:10]} --how rule --by <rule>",
                f"catalyst signal settle {w.commit[:10]} --how dismiss --intent <why>",
            ]
            items.append(_item(kind, w.commit[:10], title, evidence, settle))
    behind = None if dep.standalone else signals.incoming(dep)
    if behind:  # the others are told once a settlement is published (fw-STRUCTURE-000036)
        changed = ", ".join(f"{r['id']} {r['change']}" for r in behind["rules"])
        title = f"the shared criterion has {behind['behind']} commit(s) this one lacks" + (
            f": rules {changed}" if changed else ""
        )
        items.append(
            _item(KINDS[10], behind["branch"], title, behind, ["catalyst share pull", "catalyst open --fetch"])
        )
    items.sort(key=lambda i: (KINDS.index(i["kind"]), not i["evidence"].get("yours")))
    counts = {kind: sum(1 for i in items if i["kind"] == kind) for kind in KINDS}
    return {"items": items, "counts": counts}


def _roles(decided_by: dict[str, list[str]]) -> list[str]:
    """Every role named, once."""
    return list(dict.fromkeys(r for roles in decided_by.values() for r in roles))


def render(found: dict) -> str:
    if not found["items"]:
        return "nothing waits\n"
    titles = {
        KINDS[0]: "commits made outside catalyst",
        KINDS[1]: "changes not journaled",
        KINDS[2]: "reconciliation cases",
        KINDS[3]: "analyses to decide",
        KINDS[4]: "approvals waiting",
        KINDS[5]: "proposals to decide",
        KINDS[6]: "overdue",
        KINDS[7]: "moves merges propose",
        KINDS[8]: "commit-warnings to settle",
        KINDS[9]: "commit-breaks to settle",
        KINDS[10]: "your criterion is behind",
    }
    lines = []
    for kind in KINDS:
        mine = [i for i in found["items"] if i["kind"] == kind]
        if not mine:
            continue
        lines.append(f"{titles[kind]}: {len(mine)}")
        for i in mine:
            ev = i["evidence"]
            about = (
                ev.get("entity") or ev.get("author") or ev.get("gate") or ev.get("escalate_to") or ev.get("owner") or ""
            )
            lines.append(f"  {i['id']}  {i['title']}" + (f"  ({about})" if about else ""))
            if ev.get("decided_by"):
                who = "yours to decide" if ev.get("yours") else "decided by " + ", ".join(_roles(ev["decided_by"]))
                lines.append(f"      {who}: {', '.join(ev['decided_by'])}")
            lines.append(f"      {'  |  '.join(i['settle'])}")
    total = len(found["items"])
    return "\n".join(lines) + f"\n{total} item{'' if total == 1 else 's'} waiting\n"
