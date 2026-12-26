"""VS Code workspace criterion (roadmap R3.1b)."""

import json
import sys
from pathlib import Path

import pytest

import project_file as pf
import schema_check
from catalyst import move, workspace as ws
from catalyst.__main__ import main
from catalyst.corpus import load_corpus
from catalyst.deployment import load
from catalyst.validate import ERROR, validate
from catalyst_fixtures import USERID, make_project

pytestmark = pytest.mark.skipif(sys.version_info < (3, 11), reason="catalyst.toml needs Python 3.11+")
KERNEL = Path(__file__).resolve().parent.parent / "framework" / "kernel"
SHARED = f"ws-SHARED-000001-{USERID}"


def _workspace(tmp_path):
    a = make_project(tmp_path / "a", git=True)
    move.to_home(a, runtime=False)
    b = make_project(tmp_path / "b", git=True)
    pointer = b / "app.catalyst"
    pointer.write_text(pointer.read_text(encoding="utf-8").replace('"app"', '"billing"'), encoding="utf-8")
    move.to_home(b, runtime=False)
    (tmp_path / "docs").mkdir()
    file = tmp_path / "platform.code-workspace"
    file.write_text(
        '{\n  // the platform\n  "folders": [\n    {"path": "a/app"},\n    {"path": "b/app"}, '
        '/* no catalyst */ {"path": "docs"},\n  ],\n  "settings": {"x": "a // not a comment"},\n}\n',
        encoding="utf-8",
    )
    return file, a, b


def test_a_workspace_file_with_comments_and_trailing_commas_is_read(tmp_path):
    file, a, b = _workspace(tmp_path)
    name, folders = ws.read(file)
    assert name == "platform" and folders == [a.resolve(), b.resolve(), (tmp_path / "docs").resolve()]
    assert ws.members(file) == [a.resolve(), b.resolve()]


def test_init_creates_the_meta_criterion_and_registers_the_members(tmp_path):
    file, a, b = _workspace(tmp_path)
    root, steps = ws.init(file, KERNEL, "Ada Lovelace", "ada")
    assert root == pf.workspace_criterion("platform") and (root / "rules" / "rules.md").is_file()
    # people are catalyst-users' (design 29): the pointer and the first signer, no users.json
    pointer = json.loads((root / "IAM" / "identity.json").read_text(encoding="utf-8"))
    assert pointer["provider"] == "static" and pointer["people"][0]["name"] == "Ada Lovelace"
    assert json.loads((root / "IAM" / "signers.jsonl").read_text(encoding="utf-8").splitlines()[0])["username"] == "ada"
    assert not (root / "IAM" / "users" / "users.json").exists()
    for project in (a, b):
        assert pf.read(project / "catalyst.toml")["workspace"] == "platform"
    assert [r["member"] for r in ws.status(file)["folders"]] == [True, True, False]
    with pytest.raises(ws.WorkspaceError, match="already exists"):
        ws.init(file, KERNEL, "Ada Lovelace")


def test_init_journals_each_member_s_catalyst_toml_in_that_member(tmp_path):
    """BUG-000066: init wrote each member's catalyst.toml and journaled it only in the workspace criterion, so
    every member's check failed on an unjournaled catalyst.toml."""
    from catalyst import check, journal

    file, a, b = _workspace(tmp_path)
    ws.init(file, KERNEL, "Ada Lovelace", "ada")
    for project in (a, b):
        dep = load(project)
        entries = [e for _, e, _ in journal.read(dep) if e and e.get("command") == "catalyst workspace init"]
        assert len(entries) == 1
        entry = entries[0]
        assert entry["actor"] == "ada" and entry["tier"] == "chore" and entry["action"] == "update"
        assert [f["path"] for f in entry["files"]] == ["catalyst.toml"]
        assert not [e for e in check.run(dep).errors if "catalyst.toml" in e]


def test_init_reports_a_member_whose_journal_it_cannot_write(tmp_path):
    file, a, b = _workspace(tmp_path)
    criterion = pf.home_criterion("billing")
    criterion.rename(criterion.with_name("away"))  # b's criterion is unreachable: its catalyst.toml is not journaled
    _, steps = ws.init(file, KERNEL, "Ada Lovelace", "ada")
    assert pf.read(b / "catalyst.toml")["workspace"] == "platform"
    refused = [s for s in steps if "catalyst.toml not journaled" in s]
    assert len(refused) == 1 and f"from {b}," in refused[0] and "journal append" in refused[0]  # a's was journaled


def test_a_member_sees_the_workspace_rules_and_pointer(tmp_path):
    """A member inherits the workspace's rules, and its pointer to catalyst-users when it has none (design 29)."""
    from catalyst import provider

    file, a, _ = _workspace(tmp_path)
    root, _ = ws.init(file, KERNEL, "Ada Lovelace", "ada")
    (root / "rules" / "ws-shared-rules.md").write_text(
        f"# Shared rules\n\n## Contents\n\n### `{SHARED}` Shared logging\n\n**Status:** ✅\n", encoding="utf-8"
    )
    from conftest import legacy_signers

    member = pf.home_criterion("app")
    # the member keeps its signers ledger (who signed its IDs), and points nowhere itself
    (member / "IAM" / "signers.jsonl").write_text("".join(json.dumps(e) + "\n" for e in legacy_signers(member)))
    (member / "IAM" / "users" / "users.json").unlink()
    dep = load(a)
    assert provider.pointer(dep) == json.loads((root / "IAM" / "identity.json").read_text(encoding="utf-8"))
    item = pf.home_criterion("app") / "items" / "ITEM-000001-first-item.md"
    item.write_text(
        item.read_text(encoding="utf-8").replace(f"`br-AUTH-000001-{USERID}`", f"`{SHARED}`"), encoding="utf-8"
    )
    corpus = load_corpus(dep)
    assert SHARED in corpus.rules and corpus.rules[SHARED][0].inherited
    assert [f for f in validate(dep, corpus) if f.level == ERROR] == []


def test_a_member_inherits_the_workspace_roles_and_cannot_propose_an_inherited_rule(tmp_path):
    """R3.1b audit (BUG-000021): roles were not inherited; proposing an inherited rule crashed."""
    from catalyst import proposals
    from catalyst.corpus import roles
    from catalyst.edit import reconciliation_level
    from catalyst.views import list_items

    file, a, _ = _workspace(tmp_path)
    root, _ = ws.init(file, KERNEL, "Ada Lovelace", "ada")
    (root / "rules" / "ws-shared-rules.md").write_text(
        f"# Shared rules\n\n## Contents\n\n### `{SHARED}` Shared logging\n\n**Status:** ✅\n", encoding="utf-8"
    )
    # the role catalogue is the roles template, for display (fw-IDENTITY-000010): a member inherits the workspace's
    template = root / "IAM" / "roles" / "templates" / "TEMPLATE-ROLES-v1.json"
    data = json.loads(template.read_text(encoding="utf-8"))
    data["roles"].append(
        {"name": "Platform Reviewer", "id": "platform-reviewer", "actions": [], "reconciliation": "full"}
    )
    template.write_text(json.dumps(data), encoding="utf-8")

    dep = load(a)
    corpus = load_corpus(dep)
    names = [r["name"] for r in roles(dep)]
    assert "Platform Reviewer" in names and len(names) == len(set(names))  # the member's own win on a clash
    assert "Platform Reviewer" in [r["name"] for r in list_items(dep, corpus, "role", [])]
    # what a person may do is catalyst-users' grants, not a role's name (fw-IDENTITY-000008)
    grace = {
        "name": "Grace Hopper",
        "git_username": "grace",
        "roles": ["Platform Reviewer"],
        "userid": "Gr4ceHop",
        "grants": ["cmd:*", "reconcile:full"],
        "reconciliation": "full",
    }
    assert reconciliation_level(dep, grace) == ("full", "catalyst-users grants")
    with pytest.raises(proposals.ProposalError, match="inherited from the workspace criterion"):
        proposals.propose(dep, corpus, SHARED, "# changed\n", grace)


def test_status_prints_the_folders_and_their_projects(tmp_path, capsys):
    file, _, _ = _workspace(tmp_path)
    assert main(["workspace", "status", str(file), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["workspace"] == "platform" and out["criterion"] is None
    assert [(r["project"], r["member"]) for r in out["folders"]] == [("app", False), ("billing", False), (None, False)]
    assert schema_check.problems(out, schema_check.load("workspace-status")) == []


# --- BUG-000087: a member criterion's CI reaches its workspace -----------------


def _shared_member(tmp_path):
    """A member whose item cites a workspace rule, the workspace criterion
    shared (an origin remote), and the member's workspace.json written."""
    import subprocess

    file, a, _ = _workspace(tmp_path)
    root, _ = ws.init(file, KERNEL, "Ada Lovelace", "ada")
    (root / "rules" / "ws-shared-rules.md").write_text(
        f"# Shared rules\n\n## Contents\n\n### `{SHARED}` Shared logging\n\n**Status:** ✅\n", encoding="utf-8"
    )
    subprocess.run(
        ["git", "-C", str(root), "remote", "add", "origin", "git@github.com:acme/platform-criterion.git"], check=True
    )
    item = pf.home_criterion("app") / "items" / "ITEM-000001-first-item.md"
    item.write_text(
        item.read_text(encoding="utf-8").replace(f"`br-AUTH-000001-{USERID}`", f"`{SHARED}`"), encoding="utf-8"
    )
    dep = load(a)
    assert ws.write_record(dep) and not ws.write_record(dep)  # written once, then unchanged
    return root, dep


def test_a_member_records_its_shared_workspace(tmp_path):
    root, dep = _shared_member(tmp_path)
    record = pf.workspace_record(dep.root)
    assert record["name"] == "platform" and record["url"] == "git@github.com:acme/platform-criterion.git"
    assert record["rule_prefixes"] == ["ws"] and record["branch"]


def test_a_bare_checkout_inherits_the_workspace_it_records_or_reports_its_references_unverified(tmp_path):
    from catalyst.deployment import load_working_copy

    root, dep = _shared_member(tmp_path)
    bare = load_working_copy(dep.root)
    assert bare.pointer == {"workspace": "platform"}
    assert [f for f in validate(bare, load_corpus(bare)) if f.level == ERROR] == []
    # the runner without its read token: not dangling, not ungrounded — unverified
    root.rename(root.parent / "elsewhere")
    corpus = load_corpus(bare)
    findings = validate(bare, corpus)
    assert [f for f in findings if f.level == ERROR] == []
    assert any(f.code == "unverified" and SHARED in f.message for f in findings)
    assert not corpus.unverified(f"br-AUTH-000009-{USERID}")  # only what the workspace defines


def test_a_record_with_an_unusable_name_is_ignored(tmp_path):
    (tmp_path / pf.WORKSPACE_RECORD).write_text(json.dumps({"name": "../escape"}), encoding="utf-8")
    assert pf.workspace_record(tmp_path) is None


@pytest.mark.parametrize(
    ("url", "https"),
    [
        ("git@github.com:acme/p.git", "https://github.com/acme/p.git"),
        ("ssh://git@github.com/acme/p.git", "https://github.com/acme/p.git"),
        ("https://gitlab.com/acme/p.git", "https://gitlab.com/acme/p.git"),
        ("/srv/git/p.git", None),
    ],
)
def test_a_workspace_url_is_fetched_over_https(url, https):
    assert ws.https_url(url) == https


def test_fetch_sends_the_token_to_github_in_a_header_only(tmp_path, monkeypatch):
    import subprocess

    _, dep = _shared_member(tmp_path)
    dest = pf.workspace_criterion("platform")
    dest.rename(dest.parent / "elsewhere")
    seen = {}

    def clone(args, **kw):
        seen.update(args=args, env=kw["env"])
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(ws.subprocess, "run", clone)
    fetched, note = ws.fetch(dep.root, "s3cret")
    assert fetched and "https://github.com/acme/platform-criterion.git" in seen["args"]
    assert not any("s3cret" in a for a in seen["args"])
    assert seen["env"]["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
    assert seen["env"]["GIT_TERMINAL_PROMPT"] == "0"


def test_fetch_without_a_token_never_fails(tmp_path, monkeypatch, capsys):
    import subprocess

    _, dep = _shared_member(tmp_path)
    assert ws.fetch(dep.root)[0]  # already on this machine
    dest = pf.workspace_criterion("platform")
    dest.rename(dest.parent / "elsewhere")
    monkeypatch.setattr(
        ws.subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 128, "", "fatal: denied\n")
    )
    monkeypatch.delenv(ws.TOKEN_ENV, raising=False)
    assert main(["workspace", "fetch", "--criterion", str(dep.root)]) == 0
    assert "no read token" in capsys.readouterr().err
    assert main(["workspace", "fetch", "--criterion", str(tmp_path)]) == 0  # no record: nothing to fetch


def test_criterion_create_shares_a_workspace_criterion(tmp_path):
    """BUG-000087: create refused a workspace criterion (no product, no .criterion link)."""
    import subprocess

    from catalyst import criterion as cr
    from catalyst.deployment import load_working_copy

    file, _, _ = _workspace(tmp_path)
    root, _ = ws.init(file, KERNEL, "Ada Lovelace", "ada")
    remote = tmp_path / "platform-criterion.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    dep = load_working_copy(root)
    assert cr.is_workspace(dep) and not cr.is_workspace(load(file.parent / "a" / "app"))
    notes = cr.create(dep, str(remote), cr.DEFAULT_BRANCH, cr.CI_TEMPLATE, signer={"git_username": "ada"})
    assert any("pushed the workspace criterion" in n for n in notes)
    assert cr.run(root, "symbolic-ref", "--short", "HEAD").stdout.strip() == cr.DEFAULT_BRANCH
    assert cr.dirty(root) == [] and not (root / cr.CI_WORKFLOW).exists()
    head = cr.run(root, "rev-parse", "HEAD").stdout.strip()
    assert cr.run(remote, "rev-parse", f"refs/heads/{cr.DEFAULT_BRANCH}").stdout.strip() == head
    with pytest.raises(cr.CriterionError, match="pass its URL"):
        cr.create(dep, None, cr.DEFAULT_BRANCH, None, signer={"git_username": "ada"})


def test_a_fresh_workspace_criterion_passes_check(tmp_path):
    """BUG-000092: check asked a workspace criterion for a deployment's definitions/ and workflows/."""
    from catalyst import check
    from catalyst.deployment import load_working_copy

    file, _, _ = _workspace(tmp_path)
    root, _ = ws.init(file, KERNEL, "Ada Lovelace", "ada")
    assert not (root / "definitions").exists() and not (root / "workflows").exists()
    report = check.run(load_working_copy(root))
    assert report.errors == [] and report.scope == "workspace criterion"


def test_a_workspace_criterion_still_fails_on_what_it_holds(tmp_path):
    from catalyst import check
    from catalyst.deployment import load_working_copy

    file, _, _ = _workspace(tmp_path)
    root, _ = ws.init(file, KERNEL, "Ada Lovelace", "ada")
    (root / "rules" / "ws-shared-rules.md").write_text(
        f"# Shared rules\n\n## Contents\n\n### `{SHARED}` Shared logging\n\n**Status:** ✅\n", encoding="utf-8"
    )
    errors = check.run(load_working_copy(root)).errors
    assert errors and not any("INV-23" in e or "INV-24" in e for e in errors)


def test_a_project_criterion_is_no_workspace_criterion(tmp_path):
    _, a, _ = _workspace(tmp_path)
    assert not pf.is_workspace_criterion(pf.home_criterion("app"))
    assert not pf.is_workspace_criterion(a)


def test_sync_refuses_a_workspace_criterion(tmp_path, capsys):
    """BUG-000094: sync planned a full deployment upgrade for a workspace criterion."""
    from catalyst import sync
    from catalyst.deployment import load_working_copy

    file, _, _ = _workspace(tmp_path)
    root, _ = ws.init(file, KERNEL, "Ada Lovelace", "ada")
    before = sorted(p.relative_to(root) for p in root.rglob("*") if ".git" not in p.parts)
    assert main(["--working-copy", str(root), "sync", "plan", "--kernel", str(KERNEL)]) == 2
    assert "a workspace criterion is not synced" in capsys.readouterr().err
    assert sorted(p.relative_to(root) for p in root.rglob("*") if ".git" not in p.parts) == before
    with pytest.raises(sync.SyncError, match="not synced"):
        sync.Sources(load_working_copy(root), KERNEL, None, None, None)


def test_workspace_init_records_its_kernel_version(tmp_path):
    file, _, _ = _workspace(tmp_path)
    root, _ = ws.init(file, KERNEL, "Ada Lovelace", "ada")
    expected = (KERNEL.parent.parent / "version.txt").read_text(encoding="utf-8").strip()
    assert (root / "version.txt").read_text(encoding="utf-8").strip() == expected
    # a kernel with neither a manifest nor catalyst's checkout around it: the running release, never 0.0.0
    from catalyst import __version__

    assert ws._kernel_version(tmp_path / "nowhere") == __version__.split("+", 1)[0] != "0.0.0"


def _old_workspace(tmp_path, monkeypatch, recorded="0.0.0"):
    """A workspace criterion `init` made recording `recorded`, as one made before 0.137.4 records 0.0.0."""
    file, _, _ = _workspace(tmp_path)
    with monkeypatch.context() as m:
        m.setattr(ws, "_kernel_version", lambda kernel: recorded)
        root, _ = ws.init(file, KERNEL, "Ada Lovelace", "ada")
    return file, root


def test_upgrade_brings_a_workspace_criterion_to_the_installed_release(tmp_path, monkeypatch, capsys):
    """BUG-000096: sync refuses a workspace criterion, so nothing moved its version.txt after init."""
    from catalyst import check
    from catalyst.deployment import load_working_copy
    from catalyst_fixtures import journal_entries

    file, root = _old_workspace(tmp_path, monkeypatch)
    installed = ws.installed_release()
    assert ws.lag(root) == ("0.0.0", installed)
    assert any("workspace upgrade" in w for w in check.run(load_working_copy(root)).warnings)
    assert main(["workspace", "upgrade", str(file), "--as", "ada"]) == 0
    assert (root / "version.txt").read_text(encoding="utf-8").strip() == installed
    entry = journal_entries(root)[-1]
    assert entry["command"] == "catalyst workspace upgrade" and entry["actor"] == "ada"
    assert [f["path"] for f in entry["files"]] == [".criterion/version.txt"]
    report = check.run(load_working_copy(root))
    assert ws.lag(root) is None and not any("workspace upgrade" in w for w in report.warnings)
    count = len(journal_entries(root))
    capsys.readouterr()
    assert main(["workspace", "upgrade", str(file), "--as", "ada"]) == 0  # current: nothing written
    assert "already" in capsys.readouterr().out and len(journal_entries(root)) == count


def test_upgrade_refuses_a_criterion_ahead_of_catalyst(tmp_path, monkeypatch, capsys):
    file, root = _old_workspace(tmp_path, monkeypatch, "999.0.0")
    assert ws.lag(root) is None
    assert main(["workspace", "upgrade", str(file), "--as", "ada"]) == 1
    assert "newer than this catalyst" in capsys.readouterr().err
    assert (root / "version.txt").read_text(encoding="utf-8").strip() == "999.0.0"


def test_upgrade_is_signed_by_the_verified_identity_only(tmp_path, monkeypatch):
    file, root = _old_workspace(tmp_path, monkeypatch)
    assert main(["workspace", "upgrade", str(file), "--as", "Grace Hopper"]) == 1  # not the verified identity
    assert (root / "version.txt").read_text(encoding="utf-8").strip() == "0.0.0"


def test_pushing_a_workspace_criterion_writes_no_ci_gate(tmp_path, monkeypatch):
    """BUG-000097: push wrote a project criterion's CI gate (workflow, journal entry) into a workspace criterion."""
    import subprocess

    from catalyst import criterion as cr
    from catalyst.deployment import load_working_copy
    from catalyst_fixtures import journal_entries

    file, root = _old_workspace(tmp_path, monkeypatch)
    remote = tmp_path / "platform-criterion.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    cr.create(load_working_copy(root), str(remote), cr.DEFAULT_BRANCH, cr.CI_TEMPLATE, signer={"git_username": "ada"})
    base = cr.run(root, "rev-parse", "HEAD").stdout.strip()
    assert main(["workspace", "upgrade", str(file), "--as", "ada"]) == 0
    res = cr.push(
        load_working_copy(root), {"git_username": "ada"}, "record the kernel", open_pr=False, checker=lambda dep: ""
    )
    pushed = cr.run(remote, "diff", "--name-only", base, f"refs/heads/{res.branch}").stdout.split()
    assert (
        sorted(pushed) == sorted(p for p in pushed if p == "version.txt" or p.startswith("development/journal/"))
        and "version.txt" in pushed
    )
    assert not (root / cr.CI_WORKFLOW).exists() and not (root / cr.GATE_HASH).exists()
    assert not (root / pf.WORKSPACE_RECORD).exists()
    assert not any(e["artifact"] == "CI gate refreshed" for e in journal_entries(root))
