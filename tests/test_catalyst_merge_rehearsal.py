"""The rehearsal of the merge table (REQ-000145, STEP-000221): the situations a to g of the multi-role review, replayed
by seven people on one shared criterion, with the software-engineering module, its real types and roles, and real
pushes. What `catalyst merge report` says of each is what the owner judges the table by.

What is simulated: who is logged in, and that everyone may run every command, so that each edit meets the other
instead of becoming a proposal first (today's rule for a linked entity). Edits are made by hand and journaled. A push
that stops is settled as today's first comer would have it: the shared version stands.

Runs on the module's checkout beside catalyst, skipped without it."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from catalyst import criterion as cr, merge_report, provider
from catalyst.__main__ import main
from catalyst.deployment import load
from catalyst.identity.provider import Whoami
from catalyst_fixtures import USERID, git_init, write
from test_catalyst_criterion import git, merge_topic

SIBLING = Path(__file__).resolve().parents[2] / "catalyst-software-engineering"
ISSUER = "https://id.example.com/realms/catalyst"
PEOPLE = {  # each holds the kernel's Contributor too, as everyone is meant to
    "paul": ("product-owner",),
    "tess": ("tech-lead", "rule-steward"),
    "theo": ("tech-lead",),
    "dana": ("developer",),
    "devi": ("developer",),
    "quinn": ("qa",),
    "kim": (),  # a Knowledge Curator: a role of a module this criterion does not have
}
TABLE = """
merge:
  REQ:
    title: { decides: [product-owner], writes: [developer, tech-lead] }
    fields:
      Feature: { decides: [product-owner], writes: [developer, tech-lead] }
      Targets: { decides: [tech-lead], how: list }
      Domain: { decides: [tech-lead] }
      Assignee: { decides: [scrum-master], writes: [developer, tech-lead] }
    sections:
      Summary: { decides: [product-owner], writes: [developer, tech-lead] }
      Design / implementation plan: { decides: [tech-lead], writes: [developer] }
      Test plan: { decides: [qa], writes: [developer] }
"""
RULES = [f"br-AUTH-{n:06d}-{USERID}" for n in (1, 2, 3)]
RULE_DOC = "rules/business-rules.md"


class Team:
    """Seven people, each with a copy of one shared criterion, and what each of them does."""

    def __init__(self, tmp: Path, monkeypatch, people: list[str]):
        self.tmp, self.remote, self.now, self.reqs = tmp, tmp / "criterion.git", "paul", {}
        self.people = ["paul", *(p for p in people if p != "paul")]
        monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
        monkeypatch.setenv("GIT_CONFIG_KEY_0", "protocol.file.allow")
        monkeypatch.setenv("GIT_CONFIG_VALUE_0", "always")
        monkeypatch.setattr(provider, "verify", lambda *a, **k: self._who())
        self.at: dict[str, Path] = {}
        self._share(self._install())

    def _who(self) -> Whoami:
        roles = ("contributor", *PEOPLE[self.now])
        grants = ("cmd:*", "reconcile:full")
        return Whoami(ISSUER, f"sub-{self.now}", self.now, self.now.title(), roles=roles, grants=grants)

    def _install(self) -> Path:
        from catalyst.init import init
        from test_catalyst_init import request

        module = self.tmp / "se-module"
        shutil.copytree(SIBLING, module, ignore=shutil.ignore_patterns(".git"))
        manifest = module / "module.yaml"
        text = re.sub(r"^kernel_version: .*$", 'kernel_version: ">=0.0.0"', manifest.read_text("utf-8"), flags=re.M)
        manifest.write_text(text if re.search(r"^merge:", text, re.M) else text + TABLE, encoding="utf-8")
        req = request(self.tmp, module_id="software-engineering", module=module)
        init(req)
        root = load(req.project).root
        write(root / "IAM" / "identity.json", f'{{"provider": "keycloak", "issuer": "{ISSUER}"}}')
        rules = "".join(f"\n### `{r}` Rule {n}\n\n**Status:** ✅\n\nWording {n}.\n" for n, r in enumerate(RULES, 1))
        write(root / RULE_DOC, (root / RULE_DOC).read_text("utf-8") + rules)
        domains = root / "rules" / "domains" / "domains.md"
        row = "| [`AUTH`](br-AUTH-authentication.md) | rules/business-rules.md | 2026-01-01 |\n"
        write(domains, domains.read_text("utf-8") + "\n| Code | Document | Defined |\n|---|---|---|\n" + row)
        return req.project

    def _share(self, project: Path) -> None:
        """Paul opens the requirements and shares the criterion; the others join it."""
        self.at["paul"] = project
        for rel in ("IAM/identity.json", RULE_DOC, "rules/domains/domains.md"):  # `_install` wrote them by hand
            self.journal("paul", load(project).root / rel, "the rehearsal's rules")
        for name in ("a", "b1", "b2", "d", "f"):
            fields = ("--field", f"Targets={RULES[0]}", "--field", "Domain=AUTH")
            fields += ("--command", "/create-req", "--tier", "feature")
            self.run("paul", "new", "REQ", "--title", f"Situation {name}", *fields)
            root = load(project).root
            self.reqs[name] = max((root / "requirements").glob("REQ-*.md")).relative_to(root).as_posix()
        root = load(project).root
        for repo in (root, project):
            if not (repo / ".git").exists():
                git_init(repo)
            git(repo, "add", "-A")
            subprocess.run(["git", "-C", str(repo), *self._ident("paul"), "commit", "-qm", "start"], check=False)
        product = self.tmp / "product.git"
        for bare in (self.remote, product):
            subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
        cr.create(load(project), str(self.remote), "criterion", cr.CI_TEMPLATE, signer=self._signer("paul"))
        git(project, "add", "-A")
        subprocess.run(["git", "-C", str(project), *self._ident("paul"), "commit", "-qm", "share"], check=False)
        git(project, "push", "-q", str(product), "HEAD:refs/heads/main")
        for who in self.people:
            if who != "paul":
                self.at[who] = self.tmp / who / "app"
                subprocess.run(["git", "clone", "-q", "-b", "main", str(product), str(self.at[who])], check=True)
                self.now = who
                cr.join(self.at[who], signer={"name": who.title(), "git_username": who})
            for key, value in (("user.name", who.title()), ("user.email", f"{who}@example.com")):
                git(load(self.at[who]).root, "config", key, value)

    @staticmethod
    def _ident(who: str) -> list[str]:
        return ["-c", f"user.name={who.title()}", "-c", f"user.email={who}@example.com"]

    def _signer(self, who: str) -> dict:
        self.now = who
        dep = load(self.at[who])
        return provider.enrolled(dep, provider.signer(dep))

    def run(self, who: str, *args: str) -> None:
        self.now = who
        assert main(["--project", str(self.at[who]), *args]) == 0, args

    def edit(self, who: str, rel: str, *changes: tuple[str, str]) -> None:
        """Change a criterion file by hand (a pattern, its replacement), and journal it."""
        path = load(self.at[who]).root / rel
        text = path.read_text("utf-8")
        for pattern, new in changes:
            text, n = re.subn(pattern, lambda _, new=new: new, text, count=1, flags=re.M | re.S)
            assert n == 1, (rel, pattern)
        path.write_text(text, encoding="utf-8")
        self.journal(who, path, "edited by hand")

    def journal(self, who: str, path: Path, why: str) -> None:
        """Record a change made by hand, as the person signing."""
        say = ("--command", "chore", "--action", "update", "--artifact", "rehearsal", "--tier", "chore")
        self.run(who, "journal", "append", *say, "--intent", why, "--file", str(path), "--allow-unchanged")

    def push(self, who: str) -> bool:
        """Publish and merge a person's work; settle a conflict for the shared version. Whether it stopped."""
        signer = self._signer(who)
        dep, stopped = load(self.at[who]), False
        push = lambda: cr.push(dep, signer, "rehearsal", open_pr=False, checker=lambda _: "")  # noqa: E731
        try:
            done = push()
        except cr.CriterionConflict as conflict:
            stopped = True
            git(dep.root, "rebase", "-q", "-X", "ours", "origin/criterion")  # `ours` is the shared side here
            for rel in conflict.files:
                self.journal(who, dep.root / rel, "settled: the shared version stands")
            done = push()
        merge_topic({"tmp": self.tmp, "remote": self.remote}, done.branch)
        return stopped

    def together(self, first, second) -> bool:
        """Two people work from one version; the first one's work lands, then the second's meets it."""
        for who, act in (first, second):
            self.sync(who)
            act(who)
        self.push(first[0])
        return self.push(second[0])

    def sync(self, who: str) -> None:
        """Bring a person's copy to the shared version."""
        self.now = who
        cr.sync(load(self.at[who]))


def _section(name: str, text: str) -> tuple[str, str]:
    """The change that replaces what a `##` section holds."""
    return rf"(?<=^## {re.escape(name)}\n).*?(?=^## )", f"\n{text}\n\n"


def _field(name: str, value: str) -> tuple[str, str]:
    """The change that sets a field."""
    return rf"^\| \*\*{re.escape(name)}\*\* \|[^\n]*", f"| **{name}** | {value} |"


def _reword(n: int, text: str) -> tuple[str, str]:
    return rf"Wording {n}\.", text


# who the first and the second are, in each situation
CAST = {
    "a": ("dana", "paul"),
    "b1": ("dana", "paul"),
    "b2": ("paul", "dana"),
    "c": ("tess", "devi"),
    "d": ("dana", "devi"),
    "e": ("tess", "dana"),
    "f": ("paul", "quinn"),
    "g": ("theo", "kim"),
}


def rehearse(tmp_path: Path, monkeypatch, names: str) -> tuple[dict[str, bool], dict[str, str], dict]:
    """The situations named, played on one criterion: which pushes stopped, the requirements, and the report."""
    if not (SIBLING / "module.yaml").is_file():
        pytest.skip("catalyst-software-engineering is not checked out beside catalyst")
    chosen = names.split()
    team = Team(tmp_path, monkeypatch, sorted({who for name in chosen for who in CAST[name]}))
    req = team.reqs

    def does(rel: str, *changes):
        return lambda who: team.edit(who, rel, *changes)

    def files_a_bug(who: str) -> None:
        fields = ("--field", f"Targets={RULES[1]}", "--field", "Domain=AUTH", "--field", "Severity=Low")
        fields += ("--command", "/create-bug", "--tier", "fix")
        team.run(who, "new", "BUG", "--title", "Login fails", *fields)

    def breaks_a_rule_in_code(who: str) -> None:
        path = write(team.at[who] / "login.py", "RETRIES = 99\n")
        team.journal(who, path, "code that breaks the rule Tess is amending")

    plan, feature = "Design / implementation plan", ("`FEAT-000001`", "`FEAT-000002`")
    paul, dana = _field("Feature", feature[0]), _field("Feature", feature[1])
    done = (_field("Status", "Completed"), _section("Test plan", "Quinn's tests."))
    acts = {
        "a": (does(req["a"], _section(plan, "Dana's plan.")), does(req["a"], paul)),
        "b1": (does(req["b1"], dana), does(req["b1"], paul)),
        "b2": (does(req["b2"], paul), does(req["b2"], dana)),
        "c": (does(RULE_DOC, _reword(2, "Wording 2. Retired.")), files_a_bug),
        "d": (does(req["d"], _section(plan, "Dana's.")), does(req["d"], _section(plan, "Devi's."))),
        "e": (does(RULE_DOC, _reword(1, "Wording 1, amended.")), breaks_a_rule_in_code),
        "f": (does(req["f"], _section("Summary", "Paul's words.")), does(req["f"], *done)),
        "g": (does(RULE_DOC, _reword(3, "Theo's wording.")), does(RULE_DOC, _reword(3, "Kim's wording."))),
    }
    stopped = {name: team.together(*zip(CAST[name], acts[name], strict=True)) for name in chosen}
    team.sync("paul")
    return stopped, req, merge_report.build(load(team.at["paul"]))


def _said(rehearsed, path: str) -> dict[str, tuple]:
    """Of each part of a file that met: the verdict, who would stand, and whether what was done differs."""
    _, _, report = rehearsed
    return {
        p["part"]: (p["result"], p["stands"] and p[p["stands"]]["by"][0]["name"], p["differs"])
        for m in report["meetings"]
        for f in m["files"]
        if f["path"].endswith(path)
        for p in f["parts"]
    }


PLAN = "section:Design / implementation plan"


def _a_a_plan_and_a_feature_both_land(rehearsed) -> None:
    said = _said(rehearsed, rehearsed[1]["a"])
    assert said == {PLAN: ("lands", "dana", False), "field:Feature": ("lands", "paul", False)}


def _b_the_product_owners_feature_stands_in_either_order(rehearsed) -> None:
    assert rehearsed[0]["b1"] and rehearsed[0]["b2"]  # today, whoever comes second is stopped
    assert _said(rehearsed, rehearsed[1]["b1"]) == {"field:Feature": ("role", "paul", True)}  # Dana was first
    assert _said(rehearsed, rehearsed[1]["b2"]) == {"field:Feature": ("role", "paul", False)}


def _c_and_e_are_not_in_the_report(rehearsed) -> None:
    """No file met: a retired rule someone cites, or code against a rule being amended, is outside phase 1."""
    stopped, _, report = rehearsed
    assert not stopped["c"] and not stopped["e"]
    assert not [p for p in _said(rehearsed, RULE_DOC) if p != f"rule:{RULES[2]}"]  # situation g's, if played
    assert not [f for m in report["meetings"] for f in m["files"] if f["type"] == "BUG"]


def _d_two_developers_tie(rehearsed) -> None:
    assert rehearsed[0]["d"] and _said(rehearsed, rehearsed[1]["d"]) == {PLAN: ("tie", None, False)}


def _f_a_status_moved_by_hand_is_not_the_tables_to_judge(rehearsed) -> None:
    said = _said(rehearsed, rehearsed[1]["f"])
    assert said["field:Status"] == ("workflow", None, False)
    assert said["section:Test plan"] == ("lands", "quinn", False)
    assert said["section:Summary"] == ("lands", "paul", False)


def _g_neither_may_reword_a_rule(rehearsed) -> None:
    assert rehearsed[0]["g"]
    assert _said(rehearsed, RULE_DOC) == {f"rule:{RULES[2]}": ("proposals", None, False)}


@pytest.mark.parametrize(
    ("names", "shown"),
    [
        ("a b1 b2", [_a_a_plan_and_a_feature_both_land, _b_the_product_owners_feature_stands_in_either_order]),
        ("c d e", [_c_and_e_are_not_in_the_report, _d_two_developers_tie]),
        ("f g", [_f_a_status_moved_by_hand_is_not_the_tables_to_judge, _g_neither_may_reword_a_rule]),
    ],
)
def test_the_seven_situations(tmp_path, monkeypatch, names, shown):
    """Real pushes take their time: three groups, played side by side. `CATALYST_REHEARSAL_REPORT=<file>` plays all
    on one criterion instead, and writes what `catalyst merge report` says of it."""
    report_to = os.environ.get("CATALYST_REHEARSAL_REPORT")
    rehearsed = rehearse(tmp_path, monkeypatch, " ".join(CAST) if report_to else names)
    text = merge_report.render(rehearsed[2])
    if report_to:
        Path(report_to).write_text(text, encoding="utf-8")
    assert rehearsed[2]["counts"]["unknown"] == 0
    for check in shown:
        check(rehearsed)
