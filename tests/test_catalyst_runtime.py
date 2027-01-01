"""Per-criterion runtime and launcher (roadmap R3.1a)."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import package_release
import project_file
from catalyst import runtime as rt
from catalyst_fixtures import make_project

REPO = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(
    shutil.which("uv") is None and sys.version_info < (3, 13), reason="a runtime needs uv or Python 3.13+"
)


@pytest.fixture(scope="module")
def pyz(tmp_path_factory):
    return package_release.build_cli(REPO, tmp_path_factory.mktemp("cli") / "catalyst.pyz")


def _run(python: Path, *args, cwd=None):
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    return subprocess.run([str(python), *args], capture_output=True, text=True, encoding="utf-8", cwd=cwd, env=env)


def _home_project(tmp_path):
    project = make_project(tmp_path / "w")
    target = project_file.home_criterion("app")
    target.parent.mkdir(parents=True)
    shutil.move(str(project / ".criterion"), target)
    return project, target


def test_a_runtime_is_built_once_and_copied_into_each_criterion(tmp_path, pyz):
    _, criterion = _home_project(tmp_path)
    venv, changed = rt.install_into(criterion, "1.0.0", pyz)
    assert changed and rt.installed_version(venv) == "1.0.0"
    out = _run(rt.venv_python(venv), "-m", "catalyst", "--version")
    assert out.returncode == 0 and out.stdout.startswith("catalyst "), out.stderr
    assert rt.install_into(criterion, "1.0.0", pyz) == (venv, False)  # already there
    assert "/.venv" in (criterion / ".gitignore").read_text(encoding="utf-8").splitlines()
    rt.install_into(criterion, "2.0.0", pyz)  # another pin replaces it
    assert rt.installed_version(venv) == "2.0.0"
    assert sorted(p.name for p in rt.runtimes().iterdir()) == ["1.0.0", "2.0.0"]  # both kept


def test_a_runtime_keeps_catalyst_compiled(tmp_path, pyz):
    """Python keeps nothing it compiles from a zip, so a runtime that ran from catalyst.pyz compiled all of catalyst at
    every command. Its code is unpacked and compiled once, and a criterion's copy uses the same compiled files."""
    _, criterion = _home_project(tmp_path)
    venv, _ = rt.install_into(criterion, "1.0.0", pyz)
    ran = _run(rt.venv_python(venv), "-v", "-m", "catalyst", "where", "--help")
    assert ran.returncode == 0, ran.stderr
    code = [line for line in ran.stderr.splitlines() if line.startswith("# code object from")]
    own = [line for line in code if "catalyst-app" in line or "catalyst.pyz" in line]
    assert not [line for line in own if ".pyc" not in line], "compiled again"
    assert [line for line in ran.stderr.splitlines() if "catalyst-app" in line and "matches" in line]


def test_an_unpacked_runtime_still_knows_its_catalyst_pyz(tmp_path, pyz):
    """What vendors the CLI or reads the bundled kernel needs the file itself, unchanged."""
    _, criterion = _home_project(tmp_path)
    venv, _ = rt.install_into(criterion, "1.0.0", pyz)
    code = (
        "from pathlib import Path; from catalyst import bundle, runtime; import sys;"
        "print(bundle.running_pyz()); print(runtime.own_pyz(Path('.')));"
        "print(bundle.default_kernel(Path(sys.argv[1])))"
    )
    out = _run(rt.venv_python(venv), "-c", code, str(tmp_path / "k"))
    assert out.returncode == 0, out.stderr
    running, own, kernel = map(Path, out.stdout.splitlines())
    assert running == own and running.read_bytes() == pyz.read_bytes()
    assert (kernel / "rules-of-rules.template.md").is_file()


def test_the_launcher_runs_the_projects_criterion_or_a_legacy_vendored_cli(tmp_path, pyz):
    project, criterion = _home_project(tmp_path)
    rt.install_into(criterion, "1.0.0", pyz)
    launcher = rt.install_launcher()
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    (project / "src").mkdir()
    env["PWD"] = str(project / "src")
    out = subprocess.run(
        [sys.executable, str(launcher), "where", "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=project / "src",
        env=env,
    )
    assert out.returncode == 0 and '"kind": "home"' in out.stdout, out.stderr

    legacy = make_project(tmp_path / "legacy")
    pointer = legacy / "app.catalyst"
    pointer.write_text(pointer.read_text(encoding="utf-8").replace('"app"', '"legacy-app"'), encoding="utf-8")
    (legacy / ".criterion" / "bin").mkdir(parents=True)
    shutil.copyfile(pyz, legacy / ".criterion" / "bin" / "catalyst.pyz")
    env["PWD"] = str(legacy)
    out = subprocess.run(
        [sys.executable, str(launcher), "where", "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=legacy,
        env=env,
    )
    assert out.returncode == 0 and '"kind": "legacy"' in out.stdout, out.stderr


def test_outside_any_project_the_launcher_uses_the_newest_runtime(tmp_path, pyz):
    rt.ensure_runtime("1.2.0", pyz)
    rt.ensure_runtime("1.10.0", pyz)
    launcher = rt.install_launcher()
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    work = tmp_path / "user" / "work"  # under a home whose `.catalyst` directory is no pointer
    (tmp_path / "user" / ".catalyst").mkdir(parents=True)
    work.mkdir()
    env["PWD"] = str(work)
    out = subprocess.run(
        [sys.executable, str(launcher), "--version"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=work,
        env=env,
    )
    assert out.returncode == 0 and out.stdout.startswith("catalyst "), out.stderr


def test_mcp_always_runs_the_newest_runtime(tmp_path, pyz):
    project, _ = _home_project(tmp_path)  # its criterion has no runtime of its own
    rt.ensure_runtime("1.0.0", pyz)
    launcher = rt.install_launcher()
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["PWD"] = str(project)
    run = lambda *args: subprocess.run(
        [sys.executable, str(launcher), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=project,
        env=env,
        input="",
    )
    assert run("where").returncode != 0
    out = run("mcp")
    assert out.returncode == 0 and out.stdout == "", out.stderr


def test_an_upgrade_runs_the_newest_runtime_when_the_projects_is_older(tmp_path, pyz):
    """A project's old catalyst may not know how to reach the release asked for; everything else keeps running it."""
    project, criterion = _home_project(tmp_path)
    venv, _ = rt.install_into(criterion, "1.9.0", pyz)
    for pth in venv.rglob("catalyst.pth"):  # the project's own catalyst cannot run: what answers is the newest
        pth.unlink()
    (criterion / "version.txt").write_text("1.9.0\n", encoding="utf-8")
    rt.ensure_runtime("1.10.0", pyz)
    launcher = rt.install_launcher()
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["PWD"] = str(project)

    def answers(*args: str) -> bool:
        out = subprocess.run(
            [sys.executable, str(launcher), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=project,
            env=env,
        )
        return "No module named catalyst" not in out.stderr

    assert answers("sync", "--help")
    assert answers("--project", str(project), "sync", "--help")
    assert answers("agent", "run", "--json", "--agent", "nobody", "sync-framework", "1.10.0")
    assert not answers("agent", "run", "--agent", "nobody", "check-rules")
    assert not answers("where") and not answers("check", "sync")

    (criterion / "version.txt").write_text("1.10.0\n", encoding="utf-8")  # as new as the newest: its own
    assert not answers("sync", "--help")


def test_newest_runtime_is_by_version_then_build_time_never_by_build_hash(tmp_path, pyz):
    old = rt.ensure_runtime("1.2.0+gf4972074a5fc", pyz)
    for pth in old.rglob("catalyst.pth"):  # the older build cannot run catalyst
        pth.unlink()
    os.utime(old, (1, 1))
    rt.ensure_runtime("1.2.0+gd48e5a5", pyz)
    launcher = rt.install_launcher()
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    work = tmp_path / "user" / "work"  # under a home whose `.catalyst` directory is no pointer
    (tmp_path / "user" / ".catalyst").mkdir(parents=True)
    work.mkdir()
    env["PWD"] = str(work)
    out = subprocess.run(
        [sys.executable, str(launcher), "--version"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=work,
        env=env,
    )
    assert out.returncode == 0 and out.stdout.startswith("catalyst "), out.stderr


def _fake_runtime(version: str, mtime: float) -> Path:
    path = rt.runtimes() / version
    path.mkdir(parents=True)
    (path / rt.MARKER).write_text(version + "\n", encoding="utf-8")
    (path / "payload").write_bytes(b"x" * 1000)
    os.utime(path, (mtime, mtime))
    return path


def test_prune_lists_then_removes_only_what_no_criterion_uses(tmp_path, monkeypatch, capsys):
    """REQ-000104: a runtime stays while a criterion's .venv carries it, it runs, or it is the newest."""
    import schema_check
    from catalyst.__main__ import main

    monkeypatch.setenv("CATALYST_HOME", str(tmp_path / "home"))

    for i, version in enumerate(["0.1.0", "0.2.0", "0.2.0+gabc", "0.3.0", "0.4.0", "0.9.0"]):
        _fake_runtime(version, 1000 + i)
    (rt.runtimes() / ".0.5.0.building").mkdir()
    for kind, name, version in [("projects", "a", "0.2.0"), ("projects", "b", "0.2.0"), ("workspaces", "w", "0.3.0")]:
        venv = project_file.home() / kind / name / "criterion" / ".venv"
        venv.mkdir(parents=True)
        (venv / rt.MARKER).write_text(version + "\n", encoding="utf-8")
    dry = rt.prune("0.4.0")
    assert [k["version"] for k in dry["kept"]] == ["0.2.0", "0.3.0", "0.4.0", "0.9.0"]
    assert dry["kept"][0]["why"] == "used by projects/a, projects/b" and dry["kept"][-1]["why"] == "newest"
    assert sorted(r["version"] for r in dry["removed"]) == [".0.5.0.building", "0.1.0", "0.2.0+gabc"]
    assert dry["bytes"] >= 2000 and not dry["applied"]
    assert schema_check.problems(dry, schema_check.load("runtime-prune")) == []
    assert (rt.runtimes() / "0.1.0").is_dir()  # a dry run removes nothing

    assert main(["runtime", "prune"]) == 0
    out = capsys.readouterr().out
    assert "remove  0.1.0" in out and "re-run with --yes" in out and (rt.runtimes() / "0.1.0").is_dir()
    monkeypatch.setattr("catalyst.version_string", lambda: "0.4.0")  # the running catalyst's own runtime stays
    assert main(["runtime", "prune", "--yes", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["applied"] and len(payload["removed"]) == 3
    left = sorted(p.name for p in rt.runtimes().iterdir())
    assert "0.1.0" not in left and "0.2.0+gabc" not in left and ".0.5.0.building" not in left
    assert set(left) == {"0.2.0", "0.3.0", "0.4.0", "0.9.0"}
    assert main(["runtime", "prune"]) == 0 and "nothing to prune" in capsys.readouterr().out
