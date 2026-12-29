"""The rehearsal with the merge table on (REQ-000149, STEP-000246): the situations of `test_catalyst_merge_rehearsal`
played again by people who hold only what their roles give them, once by hand and once with catalyst's own verbs. Both
ways land the same: the role that decides a part changes it, whoever lands first, and anyone else's change to it waits.

What is simulated: who is logged in, and what the provider vouches for, computed from the module's and the kernel's own
roles. Paul sets the criterion up as its admin, then is a Product Owner like any other."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from catalyst import by_hand, criterion as cr, edit, proposals
from catalyst.__main__ import main
from catalyst.corpus import Artifact, load_corpus
from catalyst.deployment import Deployment, load
from catalyst.edit import EditError
from catalyst.identity.provider import Whoami
from module_loader import parse_simple_yaml
from test_catalyst_criterion import merge_topic
from test_catalyst_merge_rehearsal import (  # fmt: skip
    CAST,
    ISSUER,
    PEOPLE,
    RULE_DOC,
    RULES,
    SIBLING,
    Played,
    Team,
    _field,
    _reword,
    _section,
)

KERNEL = Path(__file__).resolve().parents[1] / "framework" / "kernel"
PLAN = "Design / implementation plan"


def _grants(roles: tuple[str, ...]) -> tuple[str, ...]:
    """What the provider grants for these roles: their commands, and their highest reconciliation level."""
    kernel = json.loads((KERNEL / "templates" / "roles.template.json").read_text("utf-8"))["roles"]
    module = parse_simple_yaml((SIBLING / "module.yaml").read_text("utf-8"))["roles"]
    out = set()
    for role in (*kernel, *module):
        if role["id"] in roles:
            out |= {f"cmd:{a[1:]}" for a in role["actions"] if a.startswith("/")}
            out.add(f"reconcile:{role['reconciliation']}")
    return tuple(sorted(out))


class Staff(Team):
    """The team, each with the rights of their roles once Paul has turned the table on."""

    staffed = False
    features: list[str]

    def _who(self) -> Whoami:
        if not self.staffed:
            return super()._who()
        roles = ("contributor", *PEOPLE[self.now])
        return Whoami(ISSUER, f"sub-{self.now}", self.now, self.now.title(), roles=roles, grants=_grants(roles))

    def start(self) -> None:
        """Paul, still the admin, plans two features, agrees to the table and shares it all."""
        for title in ("Sign in", "Sign out"):
            self.run("paul", "new", "FEAT", "--title", title, "--command", "/create-feature", "--tier", "feature")
        self.features = sorted(art.id for art in load_corpus(load(self.at["paul"])).by_prefix["FEAT"])
        self.run("paul", "merge", "on", "--yes")
        self.push("paul")
        self.staffed = True

    def push(self, who: str, answer: str = "") -> Played:
        """Publish and merge a person's work, agreeing that what others decide becomes proposals. Nothing else is
        asked: no part is left that both sides may change."""
        signer = self._signer(who)
        dep = load(self.at[who])
        done = cr.push(dep, signer, "rehearsal", False, lambda _: "", answers={by_hand.PROPOSE: "yes"})
        merge_topic({"tmp": self.tmp, "remote": self.remote}, done.branch)
        return Played([], done.cases, done.together)

    def dep(self, who: str) -> Deployment:
        self.sync(who)
        return load(self.at[who])

    def text(self, rel: str) -> str:
        """A file as everyone has it now."""
        return (self.dep("paul").root / rel).read_text("utf-8")

    def cases(self, of: str) -> list[Artifact]:
        """The open proposals for a file, as everyone has them now."""
        dep = self.dep("paul")
        corpus = load_corpus(dep)
        found = [(art, proposals.info(dep, corpus, art)) for art in corpus.by_prefix.get("RECON", [])]
        return [art for art, what in found if what["path"] == of and what["status"] in proposals.OPEN]

    def open(self, of: str) -> dict[str, dict[str, list[str]]]:
        """The open proposals for a file: who made each, and who decides each part of it."""
        cases = self.cases(of)
        dep = load(self.at["paul"])
        corpus = load_corpus(dep)
        return {str(art.get("Signed-off-by")): proposals.decided_by(dep, corpus, art) for art in cases}


@pytest.fixture
def staff(tmp_path, monkeypatch):
    """Everyone who plays in `names`, on one criterion with the table on."""
    if not (SIBLING / "module.yaml").is_file():
        pytest.skip("catalyst-software-engineering is not checked out beside catalyst")

    def play(names: str) -> Staff:
        team = Staff(tmp_path, monkeypatch, sorted({"tess", *(who for name in names.split() for who in CAST[name])}))
        team.start()
        return team

    return play


def _id(team: Staff, rel: str) -> str:
    """The ID of the entity in a file."""
    return next(
        i for i, (art, *_) in load_corpus(load(team.at["paul"])).artifacts.items() if art.file.name == Path(rel).name
    )


def _change(team: Staff, way: str, rel: str, section: tuple[str, str] | None = None, feature: int = 0):
    """What sets a section or the feature of a requirement: by hand, or with `catalyst edit` and `catalyst link`."""

    def act(who: str) -> None:
        found = team.features[feature - 1] if feature else ""
        if way == "hand":
            team.edit(who, rel, _section(*section) if section else _field("Feature", f"`{found}`"))
        elif section:
            team.run(who, "edit", _id(team, rel), "--section", "=".join(section), "--intent", "rehearsal")
        else:
            team.run(who, "link", _id(team, rel), "Feature", found, "--intent", "rehearsal")

    return act


@pytest.mark.parametrize("way", ["hand", "verb"])
def test_a_and_b_the_product_owners_feature_lands_in_either_order(staff, way):
    team = staff("a b1 b2")
    a, b1, b2 = (team.reqs[n] for n in ("a", "b1", "b2"))
    paul, dana = ({"feature": n} for n in (1, 2))
    team.together(("dana", _change(team, way, a, (PLAN, "Dana's plan."))), ("paul", _change(team, way, a, **paul)), "")
    team.together(("dana", _change(team, way, b1, **dana)), ("paul", _change(team, way, b1, **paul)), "")
    team.together(("paul", _change(team, way, b2, **paul)), ("dana", _change(team, way, b2, **dana)), "")
    assert "FEAT-000001" in team.text(a) and "Dana's plan." not in team.text(a)
    assert team.open(a) == {"Dana": {f"section {PLAN}": ["tech-lead"]}}
    for rel in (b1, b2):
        assert "FEAT-000001" in team.text(rel) and "FEAT-000002" not in team.text(rel)
        assert team.open(rel) == {"Dana": {"field Feature": ["product-owner"]}}
    _tess_accepts_danas_plan(team, a)


def _tess_accepts_danas_plan(team: Staff, rel: str) -> None:
    """Paul does not decide the plan, and Tess does: her yes lands it beside Paul's feature."""
    (case,) = (art.id for art in team.cases(rel))
    for who in ("paul", "tess"):
        team.sync(who)
        team.now = who
        assert main(["--project", str(team.at[who]), "reconcile", case, "accept"]) == (0 if who == "tess" else 1)
    team.push("tess")
    assert "Dana's plan." in team.text(rel) and "FEAT-000001" in team.text(rel) and team.open(rel) == {}


def test_c_and_e_are_as_without_the_table(staff):
    team = staff("c e")

    def files_a_bug(who: str) -> None:
        fields = ("--field", f"Targets={RULES[1]}", "--field", "Domain=AUTH", "--field", "Severity=Low")
        team.run(who, "new", "BUG", "--title", "Login fails", *fields, "--command", "/create-bug", "--tier", "fix")

    retires = lambda who: team.edit(who, RULE_DOC, (r"(?<=Rule 2\n\n)\*\*Status:\*\* ✅", "**Status:** 🗑"))  # noqa: E731
    assert len(team.together(("tess", retires), ("devi", files_a_bug), "").together) == 1
    team.sync("tess")
    team.edit("tess", RULE_DOC, _reword(1, "Wording 1, amended."))
    assert team.push("tess") == Played([], [], []) and "Wording 1, amended." in team.text(RULE_DOC)


@pytest.mark.parametrize("way", ["hand", "verb"])
def test_d_f_and_g_what_nobody_there_decides_waits(staff, way):
    team = staff("d f g")
    d, f = team.reqs["d"], team.reqs["f"]
    before = team.text(d)
    team.together(*((w, _change(team, way, d, (PLAN, f"{w.title()}'s."))) for w in ("dana", "devi")), "")
    assert team.text(d) == before
    assert team.open(d) == {who: {f"section {PLAN}": ["tech-lead"]} for who in ("Dana", "Devi")}

    def completes(who: str) -> None:
        _change(team, way, f, ("Test plan", "Quinn's tests."))(who)
        if way == "hand":
            team.edit(who, f, _field("Status", "Completed"))
            return
        dep = load(team.at[who])
        with pytest.raises(EditError):  # its workflow and its guards say no
            edit.set_status(dep, load_corpus(dep), _id(team, f), "Completed", team._signer(who), ["done"])

    team.together(("paul", _change(team, way, f, ("Summary", "Paul's words."))), ("quinn", completes), "")
    assert "Quinn's tests." in team.text(f) and "Paul's words." in team.text(f)
    assert "| **Status** | Completed |" not in team.text(f)
    assert len(team.open(f)) == (1 if way == "hand" else 0)

    rules = team.text(RULE_DOC)

    def rewords(who: str) -> None:
        if way == "hand":
            team.edit(who, RULE_DOC, _reword(3, f"{who.title()}'s wording."))
            return
        new = team.tmp / f"{who}.md"
        new.write_text(rules.replace("Wording 3.", f"{who.title()}'s wording."), encoding="utf-8")
        team.run(who, "propose", RULES[2], "--from", str(new), "--intent", "rehearsal")

    team.together(("theo", rewords), ("kim", rewords), "")
    assert team.text(RULE_DOC) == rules and set(team.open(RULE_DOC)) == {"Theo", "Kim"}
    assert all("rule-steward" in roles for case in team.open(RULE_DOC).values() for roles in case.values())
