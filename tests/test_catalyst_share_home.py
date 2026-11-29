"""Sharing a home-store criterion (roadmap R3.1 stage F): the criterion is its
own git repository with a remote; a collaborator joins by cloning it into
their own $CATALYST_HOME. No submodule."""

import subprocess
import sys

import pytest

import project_file as pf
from catalyst import criterion as cr, move
from catalyst.deployment import load
from catalyst_fixtures import make_project
from test_catalyst_criterion import allow_file_submodules, git  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(sys.version_info < (3, 11), reason="catalyst.toml needs Python 3.11+")


@pytest.fixture
def shared(tmp_path, monkeypatch):
    remote, product = tmp_path / "criterion.git", tmp_path / "product.git"
    for bare in (remote, product):
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    ada_home = tmp_path / "ada-home"
    monkeypatch.setenv("CATALYST_HOME", str(ada_home))
    ada = make_project(tmp_path / "ada", git=True)
    move.to_home(ada, runtime=False)
    git(ada, "commit", "-q", "-m", "catalyst.toml")
    steps = cr.create(load(ada), str(remote), "criterion", cr.CI_TEMPLATE)
    git(ada, "commit", "-q", "-m", "share the criterion")
    git(ada, "remote", "add", "origin", str(product))
    git(ada, "push", "-q", "origin", "HEAD:refs/heads/main")
    bob = tmp_path / "bob" / "app"
    subprocess.run(["git", "clone", "-q", "-b", "main", str(product), str(bob)], check=True)
    return {
        "ada": ada,
        "bob": bob,
        "remote": remote,
        "ada_home": ada_home,
        "bob_home": tmp_path / "bob-home",
        "steps": steps,
    }


def test_create_publishes_the_home_criterion_without_a_submodule(shared):
    ada = shared["ada"]
    criterion = pf.home_criterion("app")
    assert git(criterion, "remote", "get-url", "origin") == str(shared["remote"])
    assert git(shared["remote"], "rev-parse", "criterion") == git(criterion, "rev-parse", "HEAD")
    data = pf.read(ada / "catalyst.toml")
    assert data["repoed"] is True and data["catalyst_repo_url"] == str(shared["remote"])
    assert not (ada / ".gitmodules").exists() and not (ada / ".criterion").exists()
    assert cr.status(load(ada)).mode == "home"


def test_create_signs_its_entries_as_the_verified_identity(tmp_path, monkeypatch):
    """BUG-000049 (fw-IDENTITY-000002): sharing journals as the verified signer, never the users file's first person
    or a fixed "catalyst"."""
    from catalyst import ids
    from catalyst_fixtures import journal_entries

    monkeypatch.setenv("CATALYST_HOME", str(tmp_path / "home"))
    ada = make_project(tmp_path / "ada", git=True)
    move.to_home(ada, runtime=False)
    monkeypatch.setattr(ids, "resolve_signer", lambda *_a, **_k: {"name": "Verified", "git_username": "verified"})
    cr.create(load(ada), None, "criterion", cr.CI_TEMPLATE)
    entries = [e for e in journal_entries(pf.home_criterion("app")) if e["command"] == "catalyst criterion create"]
    assert entries and {e["actor"] for e in entries} == {"verified"}


def test_create_without_a_verified_identity_journals_nothing(tmp_path, monkeypatch):
    from catalyst import ids

    monkeypatch.setenv("CATALYST_HOME", str(tmp_path / "home"))
    ada = make_project(tmp_path / "ada", git=True)
    move.to_home(ada, runtime=False)

    def nobody(*_a, **_k):
        raise ids.IdError("no verified identity")

    monkeypatch.setattr(ids, "resolve_signer", nobody)
    with pytest.raises(cr.CriterionError, match="no verified signer"):
        cr.create(load(ada), None, "criterion", cr.CI_TEMPLATE)


def test_a_collaborator_joins_by_cloning_into_their_own_home(shared, monkeypatch):
    monkeypatch.setenv("CATALYST_HOME", str(shared["bob_home"]))
    head = cr.join_home(shared["bob"], runtime=False)
    target = shared["bob_home"] / "projects" / "app" / "criterion"
    assert target.is_dir() and git(target, "symbolic-ref", "--short", "HEAD") == "criterion"
    assert head == git(target, "rev-parse", "--short", "HEAD")
    dep = load(shared["bob"])
    assert dep.root == target
    assert cr.join_home(shared["bob"], runtime=False) == head  # joining again is a no-op


def test_a_change_landed_on_the_shared_branch_reaches_the_collaborator(shared, monkeypatch):
    ada_criterion = shared["ada_home"] / "projects" / "app" / "criterion"
    monkeypatch.setenv("CATALYST_HOME", str(shared["bob_home"]))
    cr.join_home(shared["bob"], runtime=False)
    (ada_criterion / "NOTE.md").write_text("from Ada\n", encoding="utf-8")
    git(ada_criterion, "add", "NOTE.md")
    git(ada_criterion, "-c", "user.name=Ada", "-c", "user.email=a@x", "commit", "-q", "-m", "note")
    git(ada_criterion, "push", "-q", "origin", "HEAD:refs/heads/criterion")  # a merged pull request
    cr.sync(load(shared["bob"]))
    assert (shared["bob_home"] / "projects" / "app" / "criterion" / "NOTE.md").is_file()


def test_join_refuses_a_same_named_criterion_with_another_remote(shared, monkeypatch, tmp_path):
    monkeypatch.setenv("CATALYST_HOME", str(shared["bob_home"]))
    other = shared["bob_home"] / "projects" / "app" / "criterion"
    other.mkdir(parents=True)
    git(other, "init", "-q")
    git(other, "remote", "add", "origin", str(tmp_path / "elsewhere.git"))
    (other / "x").write_text("x", encoding="utf-8")
    with pytest.raises(cr.CriterionError, match="another remote"):
        cr.join_home(shared["bob"], runtime=False)


@pytest.mark.skipif(__import__("shutil").which("uv") is None, reason="a runtime build is slow without uv")
def test_the_commit_msg_hook_checks_a_home_store_project_with_its_own_runtime(tmp_path, monkeypatch):
    import os

    from catalyst import runtime as rt
    from catalyst.trace import install_hook

    monkeypatch.setenv("CATALYST_HOME", str(tmp_path / "home"))
    project = make_project(tmp_path / "w", git=True)
    move.to_home(project)
    git(project, "commit", "-q", "-m", "chore: catalyst.toml")
    rt.install_launcher()
    install_hook(project)
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    (project / "src.py").write_text("x = 1\n", encoding="utf-8")
    git(project, "add", "src.py")
    noted = subprocess.run(
        ["git", "-C", str(project), "commit", "-q", "-m", "no id here"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )
    assert noted.returncode == 0, noted.stderr  # its commit-note traces it (fw-STRUCTURE-000035)
    assert "Catalyst-Note: -1" in git(project, "log", "-1", "--format=%B")
    (project / "src.py").write_text("x = 2\n", encoding="utf-8")
    git(project, "add", "src.py")
    ok = subprocess.run(
        ["git", "-C", str(project), "commit", "-q", "-m", "chore: tidy"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )
    assert ok.returncode == 0, ok.stderr


def test_hook_install_previews_without_assent_and_writes_the_launcher_path(tmp_path, monkeypatch, capsys):
    """BUG-000051 (fw-BEHAVIOR-000004): `hook install` previews and waits for --yes. BUG-000052: a home deployment's
    hook falls back to the launcher, not a `.criterion/bin/catalyst.pyz` it does not have."""
    from catalyst.__main__ import main

    monkeypatch.setenv("CATALYST_HOME", str(tmp_path / "home"))
    project = make_project(tmp_path / "w", git=True)
    move.to_home(project, runtime=False)
    monkeypatch.chdir(project)
    hook = project / ".git" / "hooks" / "commit-msg"
    assert main(["hook", "install"]) == 3
    assert f"would write {hook}" in capsys.readouterr().out and not hook.exists()
    assert main(["hook", "install", "--yes"]) == 0
    launcher = (tmp_path / "home" / "bin" / "catalyst").as_posix()
    assert f'ROUTER = "{launcher}"' in hook.read_text(encoding="utf-8")


def test_share_create_says_it_stages_catalyst_toml(tmp_path, monkeypatch, capsys):
    from catalyst.__main__ import main

    monkeypatch.setenv("CATALYST_HOME", str(tmp_path / "home"))
    project = make_project(tmp_path / "w", git=True)
    move.to_home(project, runtime=False)
    monkeypatch.chdir(project)
    assert main(["share", "create", str(tmp_path / "remote.git")]) == 3
    assert "catalyst.toml records it and is staged in the project" in capsys.readouterr().out


def test_criterion_protect_without_assent_previews_and_exits_3(tmp_path, monkeypatch, capsys):
    """BUG-000051 (fw-BEHAVIOR-000004): protecting the shared branch waits for --yes, as every publishing command."""
    from catalyst.__main__ import main

    monkeypatch.setenv("CATALYST_HOME", str(tmp_path / "home"))
    project = make_project(tmp_path / "w", git=True)
    move.to_home(project, runtime=False)
    criterion = pf.home_criterion("app")
    if subprocess.run(["git", "-C", str(criterion), "rev-parse", "--git-dir"], capture_output=True).returncode:
        git(criterion, "init", "-q")
    git(criterion, "remote", "add", "origin", "git@github.com:o/criterion.git")
    monkeypatch.chdir(project)
    assert main(["criterion", "protect"]) == 3
    out = capsys.readouterr()
    assert "would PUT repos/o/criterion/branches/" in out.out and "--yes" in out.err
