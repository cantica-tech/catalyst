"""`catalyst setup`, the machine profile and the local Forgejo, and the providers and gates `catalyst init` proposes
and records (REQ-000125 Requirement 3, fw-STRUCTURE-000030, fw-STRUCTURE-000031). No Docker: every Docker call
goes through a recording fake."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from catalyst import local_server, profile, providers, setup
from catalyst.__main__ import main
from catalyst.init import Chosen, InitError, choose, describe

REPO = Path(__file__).resolve().parent.parent
KERNEL = REPO / "framework" / "kernel"


class FakeDocker:
    """Docker as `run` sees it: `inspect` answers the container's state; `start` and `run` change it."""

    def __init__(self, now: str = "missing", fail: bool = False):
        self.now, self.fail, self.calls = now, fail, []

    def __call__(self, cmd, **_):
        self.calls.append(cmd[:2])
        if cmd[1] == "inspect":
            if self.now == "missing":
                return SimpleNamespace(returncode=1, stdout="", stderr="no such object")
            return SimpleNamespace(returncode=0, stdout="true\n" if self.now == "running" else "false\n", stderr="")
        if self.fail:
            return SimpleNamespace(returncode=1, stdout="", stderr="port is already allocated")
        self.now = "running"
        return SimpleNamespace(returncode=0, stdout="abc\n", stderr="")


# --- the local server ----------------------------------------------------------------------------------------------
def test_the_local_server_is_created_once_then_left_running():
    docker = FakeDocker("missing")
    assert local_server.plan(docker).startswith("create and start catalyst-forgejo")
    assert "created and started" in local_server.ensure(docker, wait=0)
    assert ["docker", "run"] in docker.calls and local_server.data_dir().is_dir()
    docker.calls.clear()
    assert local_server.plan(docker) is None
    assert "already running" in local_server.ensure(docker, wait=0)
    assert {c[1] for c in docker.calls} == {"inspect"}  # idempotent: nothing started twice


def test_a_stopped_local_server_is_started_not_created_again():
    docker = FakeDocker("stopped")
    assert "start the stopped container" in local_server.plan(docker)
    assert "started the stopped container" in local_server.ensure(docker, wait=0)
    assert ["docker", "start"] in docker.calls and ["docker", "run"] not in docker.calls


def test_a_refused_start_is_reported():
    with pytest.raises(local_server.LocalServerError, match="port is already allocated"):
        local_server.ensure(FakeDocker("missing", fail=True), wait=0)


# --- the profile and setup -----------------------------------------------------------------------------------------
def test_the_profile_refuses_an_unknown_repository(tmp_path):
    bad = tmp_path / "profile.toml"
    bad.write_text('repository = "svn"\n', encoding="utf-8")
    with pytest.raises(profile.ProfileError, match="svn"):
        profile.read(bad)


def test_the_profile_gives_init_its_default_provider():
    assert profile.provider_for({"repository": "local", "provider_api": local_server.API}) == (
        "forgejo",
        local_server.API,
    )
    assert profile.provider_for({"repository": "git"}) == ("git", None)
    assert profile.provider_for({"repository": "hosted"}) == (None, None)
    assert profile.provider_for({}) == (None, None)


def test_setup_without_a_choice_asks_with_the_three_answers(capsys):
    assert main(["setup"]) == 3
    out = capsys.readouterr().out
    assert "hosted" in out and "local" in out and "plain git" in out and not profile.path().exists()


def test_setup_proposes_then_writes_the_profile_and_is_idempotent(capsys):
    assert main(["setup", "--repository", "git"]) == 3
    assert not profile.path().exists()  # proposed, nothing written (L3)
    assert main(["setup", "--repository", "git", "--yes"]) == 0
    assert profile.read() == {"repository": "git"}
    capsys.readouterr()
    assert main(["setup"]) == 0  # nothing missing: said, exit 0
    assert "✓ repository   git" in capsys.readouterr().out


def test_setup_local_writes_the_api_and_starts_the_server_once():
    docker = FakeDocker("missing")
    found = setup.plan("local", docker)
    assert found.write_profile and found.start_server and len(found.actions) == 2
    setup.apply(found, docker, wait=0)
    assert profile.read() == {"repository": "local", "provider_api": local_server.API}
    again = setup.plan(None, docker)
    assert again.actions == [] and again.source == "profile"


# --- init: the providers and gates it proposes and records --------------------------------------------------------
def _repo(path: Path, origin: str | None = None) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    if origin:
        subprocess.run(["git", "-C", str(path), "remote", "add", "origin", origin], check=True)
    return path


def test_a_flag_wins_then_a_public_origin_then_the_profile(tmp_path):
    local = {"repository": "local", "provider_api": local_server.API}
    on_github = _repo(tmp_path / "a", "git@github.com:acme/app.git")
    assert choose(on_github, machine=local).product == Chosen(("github", None), "origin's URL")
    assert choose(on_github, provider="gitlab", machine=local).product.value == ("gitlab", None)
    on_local = _repo(tmp_path / "b", "http://localhost:3000/me/app.git")
    picked = choose(on_local, machine=local)
    assert picked.product.value == ("forgejo", local_server.API) and picked.product.source.startswith("profile")
    assert picked.criterion.value == ("forgejo", local_server.API) and picked.criterion.source == "as the product's"
    assert choose(on_local, machine={}).product.value == ("git", None)  # no public host, no profile: plain git
    bare = _repo(tmp_path / "c")
    assert choose(bare, machine={}).product.value == (None, None)  # nothing to read yet: nothing recorded


def test_the_criterion_may_use_another_provider(tmp_path):
    project = _repo(tmp_path / "a", "git@github.com:acme/app.git")
    picked = choose(project, criterion_provider="forgejo", criterion_provider_api="http://forge/api/v1", machine={})
    assert picked.product.value == ("github", None)
    assert picked.criterion == Chosen(("forgejo", "http://forge/api/v1"), "--criterion-provider")


def test_an_unknown_provider_is_refused(tmp_path):
    with pytest.raises(InitError, match="svn"):
        choose(_repo(tmp_path / "a"), provider="svn", machine={})


def test_the_proposal_names_each_provider_and_each_gate_on_or_off(tmp_path):
    picked = choose(_repo(tmp_path / "a", "git@github.com:acme/app.git"), gates={"merge_checks": False}, machine={})
    text = "\n".join(describe(picked))
    assert "product provider    github  (origin's URL)" in text
    assert "criterion provider  github  (as the product's)" in text
    assert "gate (i)" in text and "gate (ii)" in text
    assert "`catalyst gate` checks product pull requests: off  (--gate-merge-checks)" in text
    assert "proposes status moves: on  (default)" in text


def _module_with_gates(base: Path) -> Path:
    from test_catalyst_init import example_module

    mod = example_module(base)
    yaml = mod / "module.yaml"
    yaml.write_text(
        yaml.read_text(encoding="utf-8")
        + "\npull_requests:\n  block:\n    - id: cites-an-artifact\n      check: cites\n"
        "  propose:\n    - id: item-done\n      type: ITEM\n      to: Done\n",
        encoding="utf-8",
    )
    return mod


def _init(tmp: Path, *extra: str) -> tuple[int, Path]:
    project = _repo(tmp / "app", "git@github.com:acme/app.git")
    subprocess.run(["git", "-C", str(project), "config", "user.name", "Grace Hopper"], check=True)
    mod = _module_with_gates(tmp)
    argv = ["--project", str(project), "init", "--name", "app", "--kernel", str(KERNEL), "--no-runtime"]
    return main([*argv, "--module", "example-process", "--module-dir", str(mod), *extra]), project


def test_init_proposes_and_exits_3_without_yes(tmp_path, capsys):
    code, project = _init(tmp_path)
    out = capsys.readouterr().out
    assert code == 3 and "catalyst init — proposed" in out and "product provider    github" in out
    assert not (project / "catalyst.toml").exists()  # nothing installed


def test_init_records_the_providers_and_writes_only_what_turns_a_gate_off(tmp_path):
    from catalyst import pr_gates
    from catalyst.deployment import load

    code, project = _init(
        tmp_path,
        "--yes",
        "--criterion-provider",
        "forgejo",
        "--criterion-provider-api",
        "http://forge/api/v1",
        "--gate-criterion-prs",
        "off",
        "--gate-merge-moves",
        "off",
    )
    assert code == 0
    dep = load(project)
    assert providers.chosen(dep.pointer, "product") == ("github", None)
    assert providers.chosen(dep.pointer, "criterion") == ("forgejo", "http://forge/api/v1")
    landing = json.loads((dep.root / "IAM" / "landing.json").read_text(encoding="utf-8"))
    assert landing["pull_requests"] is False and landing["policy"] == "standard"
    gates = json.loads((dep.root / "IAM" / "gates.json").read_text(encoding="utf-8"))
    assert gates == {"pull_requests": {"off": ["item-done"]}}
    found = pr_gates.rules(dep)
    assert [r.id for r in found.block] == ["cites-an-artifact"] and found.propose == [] and not found.problems


def test_init_with_every_gate_on_writes_no_gate_file(tmp_path):
    from catalyst.deployment import load

    code, project = _init(tmp_path, "--yes")
    assert code == 0
    root = load(project).root
    assert not (root / "IAM" / "landing.json").exists() and not (root / "IAM" / "gates.json").exists()


# --- the recorded provider is the one catalyst reaches ------------------------------------------------------------
def test_a_recorded_self_hosted_provider_wins_over_the_url():
    pointer = {"product_provider": "forgejo", "product_provider_api": "http://localhost:3000/api/v1"}
    found = providers.for_side(pointer, "product", "http://localhost:3000/me/app.git", token="t")
    assert found.name == "forgejo"
    assert providers.for_side({}, "product", "http://localhost:3000/me/app.git").name == "git"
    with pytest.raises(ValueError):
        providers.chosen({}, "elsewhere")
