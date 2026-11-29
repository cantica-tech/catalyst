"""A single-user criterion (fw-IDENTITY-000016, ADR-000050, REQ-000128): one jōshi (or duke, or duchess), verified by
the operating system and tied to a local account and machine, holds every right; only they sign; their own approvals
and acceptances count (law L4's single-user exception); and a criterion moves to and from multi-user keeping the
jōshi's userid."""

from __future__ import annotations

import json

import pytest

from catalyst import check, gates, joshi, journal, provider
from catalyst.__main__ import main
from catalyst.corpus import load_corpus
from catalyst.deployment import load
from catalyst.identity.provider import Whoami
from catalyst_fixtures import USERID, journal_entries, write
from test_catalyst_edit import _project
from test_catalyst_init import request

ISSUER = "https://id.example.com/realms/catalyst"
OTHER = "https://id.other.example/realms/solo"
POINTER = {"provider": "keycloak", "issuer": ISSUER}
RULE = f"br-AUTH-000001-{USERID}"
FIELDS = ["--field", f"Targets={RULE}", "--field", "Domain=AUTH"]
ALICE = Whoami(ISSUER, "sub-alice", "alice", "Alice Developer", roles=("developer",), grants=("cmd:*",))
BOB = Whoami(ISSUER, "sub-bob", "bob", "Bob Reviewer", roles=("reviewer",), grants=("cmd:approve",))


@pytest.fixture
def here(monkeypatch):
    """The local account and machine catalyst runs on, switchable."""
    now = {"account": {"os_user": "alice", "os_uid": 501, "name": "Alice Developer"}, "machine": "machine-A"}
    monkeypatch.setattr(joshi, "local_account", lambda: dict(now["account"]))
    monkeypatch.setattr(joshi, "machine_id", lambda: now["machine"])
    return now


@pytest.fixture
def deployment(tmp_path, monkeypatch, capsys, here):
    """A multi-user deployment pointing at catalyst-users, with a switch for who the provider says is logged in."""
    project = _project(tmp_path)
    write(project / ".criterion" / "IAM" / "identity.json", json.dumps(POINTER))
    monkeypatch.chdir(project)
    who = {"now": ALICE}
    real = provider.verify

    def verify(doc, as_user=None, transport=None):
        if joshi.is_single(doc):
            return real(doc, as_user, transport)
        if who["now"] is None:
            raise provider.ProviderError("no verified identity: not logged in")
        return who["now"]

    monkeypatch.setattr(provider, "verify", verify)
    capsys.readouterr()
    return project, who


def _pointer(project):
    return json.loads((project / ".criterion" / "IAM" / "identity.json").read_text(encoding="utf-8"))


def _single(project, who, capsys, mode="duke"):
    """Make the deployment single-user as alice; afterwards nobody is logged in to the provider."""
    assert main(["identity", "single", "--mode", mode]) == 0, capsys.readouterr().err
    capsys.readouterr()
    who["now"] = None
    return _pointer(project)


# --- the pointer and the jōshi ---------------------------------------------------------------
def test_identity_single_makes_the_verified_admin_the_joshi_bound_to_this_account_and_machine(deployment, capsys):
    project, who = deployment
    doc = _single(project, who, capsys)
    entry = provider.find(provider.ledger(project / ".criterion"), ISSUER, "sub-alice")
    assert (doc["provider"], doc["mode"]) == ("jōshi", "duke")
    assert doc["signer"]["userid"] == entry["userid"] and doc["signer"]["iss"] == ISSUER  # the userid is kept
    assert doc["binding"]["os_user"] == "alice" and doc["binding"]["os_uid"] == 501
    assert doc["binding"]["machine"] == joshi.machine_hash("machine-A") != "machine-A"  # hashed, never the id
    assert doc["previous"] == POINTER
    last = journal_entries(project / ".criterion")[-1]
    assert last["actor"] == "alice" and "single-user (duke)" in " ".join(last["intent"])
    dep = load(project)
    assert provider.problems(dep) == ([], []) and joshi.problems(dep) == []


def test_only_an_admin_makes_a_criterion_single_user(deployment, capsys):
    project, who = deployment
    who["now"] = BOB
    assert main(["identity", "single"]) == 1
    assert "only an admin" in capsys.readouterr().err
    assert _pointer(project) == POINTER


@pytest.mark.parametrize("mode", ["duke", "duchess", "jōshi", "joshi"])
def test_every_title_is_the_joshi_role_with_every_grant_and_no_login(deployment, capsys, mode):
    project, who = deployment
    doc = _single(project, who, capsys, mode)
    assert doc["mode"] == ("jōshi" if mode == "joshi" else mode)
    user = provider.signer(load(project))
    assert user["roles"] == ["jōshi"] and user["grants"] == ["cmd:*", "reconcile:full"]
    assert user["reconciliation"] == "full" and user["userid"] == doc["signer"]["userid"]
    assert main(["new", "ITEM", "--title", "Alone", *FIELDS]) == 0, capsys.readouterr().err
    assert journal_entries(project / ".criterion")[-1]["actor"] == "alice"


def test_another_account_or_machine_signs_nothing_until_rebind(deployment, capsys, here):
    project, who = deployment
    _single(project, who, capsys)
    here["machine"] = "machine-B"
    with pytest.raises(provider.ProviderError, match="identity rebind"):
        provider.signer(load(project))
    assert main(["new", "ITEM", "--title", "Elsewhere", *FIELDS]) == 1
    assert main(["identity", "rebind", "--intent", "my new laptop"]) == 0
    assert "moved from alice on machine" in capsys.readouterr().out
    assert _pointer(project)["binding"]["machine"] == joshi.machine_hash("machine-B")
    assert provider.signer(load(project))["git_username"] == "alice"
    here["account"] = {"os_user": "mallory", "os_uid": 502, "name": "Mallory"}
    assert main(["identity", "rebind"]) == 1
    assert "--new-account" in capsys.readouterr().err
    assert main(["identity", "rebind", "--new-account"]) == 0
    assert _pointer(project)["binding"]["os_user"] == "mallory"
    rebinds = [e for e in journal_entries(project / ".criterion") if e.get("artifact") == "single-user binding"]
    assert len(rebinds) == 2 and "to mallory on machine" in rebinds[-1]["intent"][-1]


def test_the_joshi_signs_only_as_themselves(deployment, capsys):
    project, who = deployment
    _single(project, who, capsys)
    with pytest.raises(provider.ProviderError, match="only its jōshi"):
        provider.signer(load(project), "bob")
    assert provider.signer(load(project), "alice")["git_username"] == "alice"


def test_check_reports_anyone_else_signing_after_the_switch(deployment, capsys):
    project, who = deployment
    _single(project, who, capsys)
    dep = load(project)
    target = project / ".criterion" / "notes.md"
    write(target, "a note\n")
    journal.append(
        dep,
        journal.AppendRequest(
            command="catalyst journal append",
            action="create",
            artifact="a note",
            targets=[],
            intent=["someone else writes"],
            files=[str(target)],
            actor="bob",
            tier="chore",
        ),
    )
    found = joshi.problems(load(project))
    assert any("bob signed after the criterion became single-user" in p for p in found)
    assert any("only the jōshi signs" in e for e in check.run(load(project)).errors)


def test_a_malformed_single_user_pointer_is_a_check_error(deployment, capsys):
    project, who = deployment
    doc = _single(project, who, capsys)
    write(project / ".criterion" / "IAM" / "identity.json", json.dumps({**doc, "mode": "baron", "binding": {}}))
    errors, _ = provider.problems(load(project))
    assert any("unknown single-user mode 'baron'" in e for e in errors)
    assert any("`binding` must name" in e for e in errors)


def test_the_title_changes_without_changing_the_joshi(deployment, capsys):
    project, who = deployment
    first = _single(project, who, capsys, "duke")
    assert main(["identity", "single", "--mode", "duchess"]) == 0
    doc = _pointer(project)
    assert doc["mode"] == "duchess" and doc["signer"] == first["signer"] and doc["since"] == first["since"]


# --- installing a single-user criterion --------------------------------------------------------
def test_init_mode_installs_a_single_user_criterion_with_no_catalyst_users(tmp_path, here):
    req = request(tmp_path, mode="duchess")
    init(req)
    dep = load(req.project)
    doc = provider.pointer(dep)
    line = provider.ledger(dep.root)[0]
    assert joshi.is_single(doc) and doc["mode"] == "duchess" and doc["signer"]["iss"] == joshi.ISSUER
    assert (line["userid"], line["sub"], line["username"]) == (
        doc["signer"]["userid"],
        doc["signer"]["sub"],
        "alice",
    )
    assert provider.signer(dep)["roles"] == ["jōshi"]
    assert provider.problems(dep) == ([], []) and joshi.problems(dep) == []


def test_init_refuses_mode_with_an_identity_issuer(tmp_path, here):
    from catalyst.init import InitError

    with pytest.raises(InitError, match="no catalyst-users"):
        init(request(tmp_path, mode="duke", identity=POINTER))


def init(req):
    from catalyst.init import init as run

    return run(req)


# --- moving to and from multi-user ---------------------------------------------------------------
def test_identity_multi_restores_the_previous_pointer_and_the_same_identity(deployment, capsys):
    project, who = deployment
    doc = _single(project, who, capsys)
    lines = len(provider.ledger(project / ".criterion"))
    who["now"] = ALICE
    assert main(["identity", "multi"]) == 0, capsys.readouterr().err
    assert "keeps userid" in capsys.readouterr().out
    assert _pointer(project) == POINTER
    assert len(provider.ledger(project / ".criterion")) == lines  # alice is the jōshi's own line
    assert provider.signer(load(project))["userid"] == doc["signer"]["userid"]


def test_identity_multi_to_another_provider_keeps_the_userid_through_succeeds(deployment, capsys):
    project, who = deployment
    doc = _single(project, who, capsys)
    who["now"] = Whoami(OTHER, "sub-a2", "alice", "Alice Developer", grants=("cmd:*",))
    assert main(["identity", "multi", "--issuer", OTHER]) == 0, capsys.readouterr().err
    line = provider.ledger(project / ".criterion")[-1]
    assert (line["userid"], line["iss"], line["succeeds"]) == (
        doc["signer"]["userid"],
        OTHER,
        {"iss": ISSUER, "sub": "sub-alice"},
    )
    assert provider.ledger_problems(project / ".criterion") == []
    assert _pointer(project) == {"provider": "keycloak", "issuer": OTHER}
    assert provider.signer(load(project))["userid"] == doc["signer"]["userid"]


def test_a_userid_on_two_identities_without_succeeds_is_still_an_error(deployment):
    project, _ = deployment
    path = project / ".criterion" / provider.SIGNERS
    line = {"userid": "Zz12Yy34", "iss": ISSUER, "sub": "a", "username": "a", "name": "A"}
    write(path, json.dumps(line) + "\n" + json.dumps({**line, "sub": "b", "username": "b"}) + "\n")
    assert any("names two identities" in p for p in provider.ledger_problems(project / ".criterion"))


def test_identity_multi_refuses_a_provider_account_that_signs_as_someone_else(deployment, capsys):
    project, who = deployment
    provider.enroll(load(project), BOB)
    _single(project, who, capsys)
    who["now"] = BOB
    assert main(["identity", "multi"]) == 1
    assert "not as the jōshi" in capsys.readouterr().err
    assert joshi.is_single(_pointer(project))


def test_a_multi_user_criterion_keeps_earlier_signers_as_history(deployment, capsys):
    project, _ = deployment
    provider.enroll(load(project), BOB)
    assert main(["identity", "single"]) == 0
    assert "kept as history, signing no more: bob" in capsys.readouterr().out
    assert provider.find(provider.ledger(project / ".criterion"), ISSUER, "sub-bob") is not None


# --- law L4's single-user exception --------------------------------------------------------------
def _gate(project, approvals=2):
    template = {"roles": [{"name": "Admin", "id": "catalyst-admin"}, {"name": "Reviewer", "id": "reviewer"}]}
    write(project / ".criterion" / "IAM" / "roles" / "templates" / "TEMPLATE-ROLES-v9.json", json.dumps(template))
    write(
        project / ".criterion" / gates.GATES,
        json.dumps(
            {
                "gates": [
                    {
                        "id": "item-done",
                        "covers": {"type": "ITEM", "to": "Done"},
                        "approvals": approvals,
                        "role": "Reviewer",
                    }
                ]
            }
        ),
    )


def test_the_joshis_own_approval_counts_and_satisfies_the_gate_while_single_user(deployment, capsys):
    project, who = deployment
    _gate(project)
    _single(project, who, capsys)
    assert main(["new", "ITEM", "--title", "Gated", *FIELDS]) == 0
    item = capsys.readouterr().out.split()[0]
    assert main(["approve", item, "--gate", "item-done", "--json"]) == 0, capsys.readouterr().err
    entry = json.loads(capsys.readouterr().out)
    assert entry[joshi.ASSENT] is True and entry["missing"] == 0
    dep = load(project)
    gate = gates.load(dep, load_corpus(dep))[0]
    assert gates.counted(dep, load_corpus(dep), gate, item) == (["alice"], 0)
    # once multi-user, the single-user assent counts for nothing
    who["now"] = ALICE
    assert main(["identity", "multi"]) == 0
    dep = load(project)
    assert gates.counted(dep, load_corpus(dep), gate, item) == ([], 2)


def test_the_joshi_accepts_their_own_proposal(deployment, capsys, tmp_path):
    import shutil

    from test_catalyst_proposals import KERNEL

    project, who = deployment
    folder = project / ".criterion" / "reconciliations" / "templates"
    folder.mkdir(parents=True)
    shutil.copyfile(KERNEL / "templates" / "reconciliation.template.md", folder / "TEMPLATE-RECONCILIATION-v1.md")
    _single(project, who, capsys)
    item = f"ITEM-000001-{USERID}"
    corpus = load_corpus(load(project))
    text = corpus.artifacts[item][0].file.read_text(encoding="utf-8")
    src = write(tmp_path / "p.md", text.replace("Text.", "Better text."))
    assert main(["propose", item, "--from", str(src), "--intent", "Clearer", "--json"]) == 0, capsys.readouterr().err
    case = json.loads(capsys.readouterr().out)["case"]
    assert main(["reconcile", case, "accept", "--intent", "Alone, I accept"]) == 0, capsys.readouterr().err
    assert journal_entries(project / ".criterion")[-1][joshi.ASSENT] is True


# --- what a single-user criterion refuses -------------------------------------------------------
def test_a_single_user_criterion_has_no_login_no_server_and_no_configure(deployment, capsys):
    project, who = deployment
    _single(project, who, capsys)
    assert main(["identity", "login"]) == 1
    assert "there is no login" in capsys.readouterr().out
    assert main(["identity", "logout"]) == 0
    capsys.readouterr()
    assert main(["identity", "configure", "--issuer", OTHER]) == 1
    assert "identity multi" in capsys.readouterr().err
    assert main(["share", "create", "https://serve.example", "--driver", "serve", "--yes"]) == 1
    assert "never served" in capsys.readouterr().err
    with pytest.raises(SystemExit, match="not shared through a server"):  # a single-user criterion is never served
        main(["members", "list"])


def test_status_and_whoami_show_the_mode_and_the_binding(deployment, capsys, here):
    project, who = deployment
    _single(project, who, capsys, "duchess")
    assert main(["identity", "status", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["provider"], out["mode"], out["jōshi"], out["here"]) == ("jōshi", "duchess", "alice", True)
    assert main(["identity", "whoami", "--json"]) == 0
    me = json.loads(capsys.readouterr().out)
    assert me["roles"] == ["jōshi"] and me["mode"] == "duchess" and me["grants"] == ["cmd:*", "reconcile:full"]
    here["machine"] = "machine-B"
    assert main(["identity", "status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["here"] is False
