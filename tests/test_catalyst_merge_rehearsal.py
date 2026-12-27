"""The rehearsal of the merges (REQ-000145, STEP-000221; replayed for REQ-000146): the situations a to g of the
multi-role review, played by seven people on one shared criterion, with the software-engineering module, its real types
and roles, and real pushes. Each shows what landed, what was asked and which cases opened, by part; and what `catalyst
merge report` says the table would have decided, which settles nothing yet.

What is simulated: who is logged in, and that everyone may run every command, so that each edit meets the other
instead of becoming a proposal first (today's rule for a linked entity). Edits are made by hand and journaled. Whoever
is asked about a part answers as `ANSWERS` has it.

Runs on the module's checkout beside catalyst, skipped without it."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

import schema_check
from catalyst import criterion as cr, merge_report, provider
from catalyst.__main__ import main
from catalyst.corpus import Artifact, load_corpus
from catalyst.deployment import Deployment, load
from catalyst.identity.provider import Whoami
from catalyst.shared_merge import DISPUTED, SHARED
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


@dataclass
class Played:
    """What came of the second push: the parts asked about, the cases disputing them, and what is wrong only together."""

    asked: list[str]
    cases: list[str]
    together: list[dict]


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

    def push(self, who: str, answer: str = SHARED) -> Played:
        """Publish and merge a person's work, answering every question with `answer`."""
        signer, asked, answers = self._signer(who), [], {}
        dep = load(self.at[who])
        push = lambda: cr.push(dep, signer, "rehearsal", False, lambda _: "", answers=answers)  # noqa: E731
        try:
            done = push()
        except cr.Unanswered as stopped:
            asked = [str(q.contested) for q in stopped.questions]
            answers = {q.code: answer for q in stopped.questions}
            done = push()
        merge_topic({"tmp": self.tmp, "remote": self.remote}, done.branch)
        return Played(asked, done.cases, done.together)

    def together(self, first, second, answer: str) -> Played:
        """Two people work from one version; the first one's work lands, then the second's meets it."""
        for who, act in (first, second):
            self.sync(who)
            act(who)
        self.push(first[0])
        return self.push(second[0], answer)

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
# what the second answers when asked: Dana gives way to the Product Owner, the others disagree
ANSWERS = {"b1": DISPUTED, "b2": SHARED, "d": DISPUTED, "g": DISPUTED}


@dataclass
class Rehearsed:
    """The situations played on one criterion: what came of each, the requirements' files, Paul's copy, the report."""

    played: dict[str, Played]
    reqs: dict[str, str]
    dep: Deployment
    report: dict

    def text(self, rel: str) -> str:
        return (self.dep.root / rel).read_text(encoding="utf-8")

    def case(self, name: str) -> Artifact:
        """The one case a situation opened, still open."""
        (case,) = self.played[name].cases or [t["case"] for t in self.played[name].together]
        (art,) = load_corpus(self.dep).artifacts[case]
        assert (art.get("Status") or "").strip() == "Open"
        return art


def rehearse(tmp_path: Path, monkeypatch, names: str) -> Rehearsed:
    """Play the situations named on one criterion."""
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
        "c": (does(RULE_DOC, (r"(?<=Rule 2\n\n)\*\*Status:\*\* ✅", "**Status:** 🗑")), files_a_bug),
        "d": (does(req["d"], _section(plan, "Dana's.")), does(req["d"], _section(plan, "Devi's."))),
        "e": (does(RULE_DOC, _reword(1, "Wording 1, amended.")), breaks_a_rule_in_code),
        "f": (does(req["f"], _section("Summary", "Paul's words.")), does(req["f"], *done)),
        "g": (does(RULE_DOC, _reword(3, "Theo's wording.")), does(RULE_DOC, _reword(3, "Kim's wording."))),
    }
    played = {
        name: team.together(*zip(CAST[name], acts[name], strict=True), answer=ANSWERS.get(name, SHARED))
        for name in chosen
    }
    team.sync("paul")
    dep = load(team.at["paul"])
    return Rehearsed(played, req, dep, merge_report.build(dep))


def _said(rehearsed: Rehearsed, path: str) -> dict[str, tuple]:
    """Of each part of a file that met: the verdict, who would stand, and whether what was done differs."""
    return {
        p["part"]: (p["result"], p["stands"] and p[p["stands"]]["by"][0]["name"], p["differs"])
        for m in rehearsed.report["meetings"]
        for f in m["files"]
        if f["path"].endswith(path)
        for p in f["parts"]
    }


PLAN = "section:Design / implementation plan"
QUIET = Played([], [], [])


def _a_a_plan_and_a_feature_both_land(rehearsed: Rehearsed) -> None:
    text = rehearsed.text(rehearsed.reqs["a"])
    assert rehearsed.played["a"] == QUIET and "Dana's plan." in text and "FEAT-000001" in text
    said = _said(rehearsed, rehearsed.reqs["a"])
    assert said == {PLAN: ("lands", "dana", False), "field:Feature": ("lands", "paul", False)}


def _b_the_first_feature_stands_and_a_dispute_holds_both(rehearsed: Rehearsed) -> None:
    """The table would have the Product Owner's stand in either order; roles settle nothing before phase 3."""
    b1, b2 = rehearsed.played["b1"], rehearsed.played["b2"]
    assert b1.asked == b2.asked == ["field Feature"]
    body = rehearsed.case("b1").file.read_text(encoding="utf-8")
    assert "FEAT-000001" in body and "FEAT-000002" in body and "FEAT-000002" in rehearsed.text(rehearsed.reqs["b1"])
    assert not b2.cases and "FEAT-000001" in rehearsed.text(rehearsed.reqs["b2"])
    assert _said(rehearsed, rehearsed.reqs["b1"]) == {"field:Feature": ("role", "paul", True)}  # Dana was first
    assert _said(rehearsed, rehearsed.reqs["b2"]) == {"field:Feature": ("role", "paul", False)}
    told = merge_report.render(rehearsed.report)
    assert f"merged; paul disputed Feature ({rehearsed.case('b1').id} holds both)" in told
    assert "merged; dana kept the shared version of Feature" in told
    assert schema_check.problems(rehearsed.report, schema_check.load("merge-report")) == []


def _c_a_rule_retired_under_a_new_bug_opens_a_case(rehearsed: Rehearsed) -> None:
    assert not rehearsed.played["c"].asked and len(rehearsed.played["c"].together) == 1
    named = rehearsed.case("c").get("Entity")
    corpus = load_corpus(rehearsed.dep)
    (bug,) = corpus.by_prefix["BUG"]
    assert bug.id in named and RULES[1] in named and corpus.rules[RULES[1]][0].retired


def _e_is_not_seen(rehearsed: Rehearsed) -> None:
    """Code against a rule being amended: no file of the criterion met, and nothing says so."""
    assert rehearsed.played["e"] == QUIET
    assert "Wording 1, amended." in rehearsed.text(RULE_DOC)


def _d_two_developers_tie(rehearsed: Rehearsed) -> None:
    assert rehearsed.played["d"].asked == ["section Design / implementation plan"]
    body = rehearsed.case("d").file.read_text(encoding="utf-8")
    assert "Dana's." in body and "Devi's." in body and "Dana's." in rehearsed.text(rehearsed.reqs["d"])
    assert _said(rehearsed, rehearsed.reqs["d"]) == {PLAN: ("tie", None, False)}


def _f_a_status_moved_by_hand_lands_with_the_rest(rehearsed: Rehearsed) -> None:
    """Making it a proposal is a rule still to build: the table leaves a Status to its workflow."""
    text = rehearsed.text(rehearsed.reqs["f"])
    assert rehearsed.played["f"] == QUIET and "Quinn's tests." in text and "Paul's words." in text
    assert "| **Status** | Completed |" in text
    said = _said(rehearsed, rehearsed.reqs["f"])
    assert said["field:Status"] == ("workflow", None, False)
    assert said["section:Test plan"] == ("lands", "quinn", False)
    assert said["section:Summary"] == ("lands", "paul", False)


def _g_neither_may_reword_a_rule(rehearsed: Rehearsed) -> None:
    """The first wording stands and the case holds both; the table would have neither land."""
    assert len(rehearsed.played["g"].asked) == 1
    body = rehearsed.case("g").file.read_text(encoding="utf-8")
    assert "Theo's wording." in body and "Kim's wording." in body and "Theo's wording." in rehearsed.text(RULE_DOC)
    assert _said(rehearsed, RULE_DOC) == {f"rule:{RULES[2]}": ("proposals", None, False)}


@pytest.mark.parametrize(
    ("names", "shown"),
    [
        ("a b1 b2", [_a_a_plan_and_a_feature_both_land, _b_the_first_feature_stands_and_a_dispute_holds_both]),
        ("c d e", [_c_a_rule_retired_under_a_new_bug_opens_a_case, _d_two_developers_tie, _e_is_not_seen]),
        ("f g", [_f_a_status_moved_by_hand_lands_with_the_rest, _g_neither_may_reword_a_rule]),
    ],
)
def test_the_seven_situations(tmp_path, monkeypatch, names, shown):
    """Real pushes take their time: three groups, played side by side. `CATALYST_REHEARSAL_REPORT=<file>` plays all
    on one criterion instead, and writes what `catalyst merge report` says of it."""
    report_to = os.environ.get("CATALYST_REHEARSAL_REPORT")
    rehearsed = rehearse(tmp_path, monkeypatch, " ".join(CAST) if report_to else names)
    text = merge_report.render(rehearsed.report)
    if report_to:
        Path(report_to).write_text(text, encoding="utf-8")
    assert rehearsed.report["counts"]["unknown"] == 0
    for check in shown:
        check(rehearsed)
