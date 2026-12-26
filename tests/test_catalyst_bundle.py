"""The kernel catalyst.pyz carries: `catalyst init` from an installed runtime, no checkout (REQ-000106)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

import package_release as pr
from catalyst import bundle
from catalyst.check import run as run_checks
from catalyst.deployment import load
from test_catalyst_init import example_module

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def pyz(tmp_path_factory) -> Path:
    return pr.build_cli(REPO, tmp_path_factory.mktemp("cli") / "catalyst.pyz")


def test_the_pyz_carries_the_kernel_and_its_version(pyz, tmp_path):
    names = set(zipfile.ZipFile(pyz).namelist())
    assert {"catalyst_kernel/rules-of-rules.template.md", "catalyst_kernel/manifest.json"} <= names
    kernel = bundle.extract_kernel(pyz, tmp_path)
    assert kernel is not None and (kernel / "INVARIANTS.md").is_file()
    manifest = json.loads((kernel / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["version"] == pr.read_kernel_version(REPO)
    entities = {p.name for p in (REPO / "framework" / "kernel" / "entities").glob("*.yaml")}
    assert {p.name for p in (kernel / "entities").glob("*.yaml")} == entities


def test_a_runtime_finds_the_pyz_it_runs_from(pyz, tmp_path):
    """A runtime runs `python -m catalyst` with the pyz on sys.path (its catalyst.pth), not `python catalyst.pyz`."""
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["PYTHONPATH"] = str(pyz)
    res = subprocess.run(
        [
            sys.executable,
            "-c",
            "from catalyst.bundle import running_pyz, checkout_kernel; print(running_pyz()); print(checkout_kernel())",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    assert res.stdout.split() == [str(pyz), "None"]


def test_init_without_kernel_uses_the_bundled_one_and_vendors_the_running_pyz(pyz, tmp_path, monkeypatch):
    from catalyst.__main__ import main

    monkeypatch.setattr(bundle, "checkout_kernel", lambda: None)  # no checkout: only the runtime's pyz
    monkeypatch.setattr(bundle, "running_pyz", lambda: pyz)
    project = tmp_path / "app"
    project.mkdir()
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    subprocess.run(["git", "-C", str(project), "config", "user.name", "Grace Hopper"], check=True)
    code = main(
        [
            "--project",
            str(project),
            "init",
            "--yes",
            "--name",
            "app",
            "--module",
            "example-process",
            "--module-dir",
            str(example_module(tmp_path)),
            "--no-runtime",
        ]
    )
    assert code == 0
    dep = load(project)
    assert (dep.root / "version.txt").read_text(encoding="utf-8").strip().startswith(pr.read_kernel_version(REPO))
    assert (dep.root / "bin" / "catalyst.pyz").read_bytes() == pyz.read_bytes()
    assert run_checks(dep).errors == []


def test_init_with_neither_a_kernel_nor_a_bundle_asks_for_one(tmp_path, monkeypatch, capsys):
    from catalyst.__main__ import main

    monkeypatch.setattr(bundle, "checkout_kernel", lambda: None)
    monkeypatch.setattr(bundle, "running_pyz", lambda: None)
    assert main(["--project", str(tmp_path), "init", "--name", "app", "--no-module"]) == 2
    assert "pass --kernel" in capsys.readouterr().err


def _installed(pyz, tmp_path, monkeypatch, bundled: bool = True) -> Path:
    """A project deployed from the pyz's kernel, run as an installed catalyst: no checkout, the pyz alone."""
    from catalyst.__main__ import main

    monkeypatch.setattr(bundle, "checkout_kernel", lambda: None)
    monkeypatch.setattr(bundle, "running_pyz", lambda: pyz)
    project = tmp_path / "app"
    project.mkdir()
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    subprocess.run(["git", "-C", str(project), "config", "user.name", "Grace Hopper"], check=True)
    init = ["--project", str(project), "init", "--yes", "--name", "app", "--module", "example-process"]
    assert main([*init, "--module-dir", str(example_module(tmp_path)), "--no-runtime"]) == 0
    if not bundled:
        monkeypatch.setattr(bundle, "running_pyz", lambda: None)
    return project


def test_definition_migrate_of_a_kernel_type_needs_no_kernel_option(pyz, tmp_path, monkeypatch, capsys):
    """BUG-000074: the migration notes' `catalyst definition migrate ledger 2` knew only the module's types."""
    from catalyst.__main__ import main

    project = _installed(pyz, tmp_path, monkeypatch)
    ledger = load(project).root / "definitions" / "ledger.md"
    ledger.write_text(
        (REPO / "framework/kernel/definitions/ledger/DEFINITION-LEDGER-v1.md").read_text(encoding="utf-8"),
        encoding="utf-8",
    )  # a deployment from before ledger v2, journaled as it was
    journaled = ["journal", "append", "--command", "chore", "--action", "update", "--artifact", "ledger v1",
                 "--file", str(ledger), "--intent", "a deployment from before ledger v2", "--tier", "chore"]  # fmt: skip
    assert main(["--project", str(project), *journaled]) == 0
    # the installed catalyst itself, the pyz alone: in this process, the checkout's kernel is always at hand
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    done = subprocess.run(
        [sys.executable, str(pyz), "--project", str(project), "definition", "migrate", "ledger", "2", "--json"],
        cwd=tmp_path, env=env, capture_output=True, text=True, encoding="utf-8", check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"definition": "ledger", "from": 1, "to": 2}
    assert ledger.read_text(encoding="utf-8") == (
        REPO / "framework/kernel/definitions/ledger/DEFINITION-LEDGER-v2.md"
    ).read_text(encoding="utf-8")


def test_definition_migrate_with_neither_a_kernel_nor_a_bundle_asks_for_one(pyz, tmp_path, monkeypatch, capsys):
    from catalyst.__main__ import main

    project = _installed(pyz, tmp_path, monkeypatch, bundled=False)
    capsys.readouterr()
    assert main(["--project", str(project), "definition", "migrate", "ledger", "2"]) == 1
    assert "pass --kernel" in capsys.readouterr().err


def test_migrate_compares_with_the_bundled_kernel_without_a_kernel_option(pyz, tmp_path, monkeypatch, capsys):
    """BUG-000074: `catalyst migrate` from an installed catalyst planned with no kernel at all."""
    from catalyst.__main__ import main

    project = _installed(pyz, tmp_path, monkeypatch)
    capsys.readouterr()
    assert main(["--project", str(project), "migrate", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["kernel"] == pr.read_kernel_version(REPO)
    monkeypatch.setattr(bundle, "running_pyz", lambda: None)
    assert main(["--project", str(project), "migrate"]) == 0
    assert "no --kernel" in capsys.readouterr().out
