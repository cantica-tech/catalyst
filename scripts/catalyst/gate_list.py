"""Every gate of a deployment in one listing (REQ-000150): `catalyst gate --list`.

Three kinds, each read by the module that enforces it, so the listing never disagrees with what is applied:

- the approval gates of `IAM/gates.json` (`catalyst.gates`, rr-META-000011);
- the pull-request gates, the installed modules' defaults overlaid by the project's (`catalyst.pr_gates`,
  fw-STRUCTURE-000031);
- the landing policy, `IAM/landing.json` or the kernel's (`catalyst.landing`, fw-STRUCTURE-000023).

Read-only. The kernel names no type, role or status here (L9): it lists what is declared.
"""

from __future__ import annotations

import dataclasses

from catalyst import gates, landing, pr_gates
from catalyst.corpus import Corpus
from catalyst.deployment import Deployment


def listing(dep: Deployment, corpus: Corpus) -> dict:
    """The gates in force, as `spec/gate-list.schema.json` describes them.

    `approval` and `landing` are `None` when their file is malformed, never an empty list: a kind that cannot be
    read is not a kind with no gate. `problems` says what is wrong with every declaration, one line each.
    """
    approval, policy = None, None
    approval_problems = gates.problems(dep, corpus)
    if not approval_problems:
        approval = [{**dataclasses.asdict(g), "source": pr_gates.PROJECT} for g in gates.load(dep, corpus)]
    rules = pr_gates.rules(dep)
    landing_problems = landing.problems(dep, corpus)
    if not landing_problems:
        data, source = landing.effective(dep)
        policy = {"source": source, "pull_requests": landing.pull_requests(dep), "policy": data}
    return {
        "approval": approval,
        "pull_requests": {
            "block": [dataclasses.asdict(r) for r in rules.block],
            "propose": [dataclasses.asdict(r) for r in rules.propose],
        },
        "landing": policy,
        "problems": [*approval_problems, *rules.problems, *landing_problems],
    }


def render(found: dict) -> str:
    """`listing`'s answer as text: each kind under its heading, `none` for a kind with nothing declared."""
    lines = ["approval gates (an entity or a rule waits for its approvals):"]
    lines += _items(found["approval"], gates.Gate)
    lines.append("pull-request gates, block (a pull request fails when a commit breaks one):")
    lines += _items(found["pull_requests"]["block"], pr_gates.BlockRule)
    lines.append("pull-request gates, propose (a merge proposes, the artifact's owner confirms):")
    lines += _items(found["pull_requests"]["propose"], pr_gates.ProposeRule)
    policy = found["landing"]
    if policy is None:
        lines += ["landing policy (how a change reaches the criterion's repository):", UNREAD]
    else:
        lines.append(f"landing policy {policy['policy'].get('policy')}, from {policy['source']}:")
        if not policy["pull_requests"]:
            lines.append("  pull requests are off: a change lands on the shared branch once `catalyst check` passes")
        lines += [f"  {line}" for line in landing.describe(policy["policy"])]
    lines += [f"ERROR   {problem}" for problem in found["problems"]]
    return "\n".join(lines)


#: What stands in the place of a kind whose declaration is malformed.
UNREAD = "  not read: its declaration is malformed (see the errors below)"


def _items(rows: list[dict] | None, kind: type) -> list[str]:
    """One indented line per gate, as its own class describes it; an approval gate's source is added to its line."""
    if rows is None:
        return [UNREAD]
    out = []
    for row in rows:
        if kind is gates.Gate:
            gate = gates.Gate(**{k: v for k, v in row.items() if k != "source"})
            out.append(f"  {gate.describe()} ({row['source']})")
        else:
            out.append(f"  {kind(**row).describe()}")
    return out or ["  none"]
