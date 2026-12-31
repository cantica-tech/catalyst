"""Command groups (REQ-000152): `catalyst <group> …` runs the program an installed module declares, once this machine
trusts that exact file."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from catalyst import command_groups
from catalyst.__main__ import main
from catalyst.check import run as run_checks
from catalyst.deployment import load
from catalyst_fixtures import write
from test_catalyst_module_install import _bare, _files, _install

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"

PROGRAM = '''"""A program that reports how it was run."""
import json, os, sys
if sys.argv[1:2] == ["exit"]:
    raise SystemExit(int(sys.argv[2]))
keys = ("CATALYST_PROJECT", "CATALYST_CRITERION", "CATALYST_CLI", "CATALYST_LOG_PART")
print(json.dumps({"args": sys.argv[1:], "cwd": os.getcwd(), "env": {k: os.environ[k] for k in keys}}))
'''

GROUP = "\ncommand_group:\n  name: example\n  program: program/example.py\n  summary: an example\n"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch) -> Path:
    """A catalyst home of its own: what one test trusts, no other does."""
    folder = tmp_path / "home"
    monkeypatch.setenv("CATALYST_HOME", str(folder))
    return folder


def _module(tmp: Path, group: str = GROUP, program: str = PROGRAM) -> tuple[Path, Path]:
    """A project with the kernel's types only, and a module with a command group, not installed yet."""
    project, module = _bare(tmp / "d")
    manifest = module / "module.yaml"
    manifest.write_text(manifest.read_text(encoding="utf-8") + group, encoding="utf-8")
    write(module / "program" / "example.py", program)
    return project, module


def _installed(tmp: Path) -> Path:
    """The project with that module installed."""
    project, module = _module(tmp)
    assert _install(project, module) == 0
    return project


def _trust(project: Path) -> int:
    """Trust the module's program on this machine."""
    return main(["--project", str(project), "module", "trust", "example-process", "--yes"])


def _catalyst(project: Path, *args: str) -> subprocess.CompletedProcess:
    """The command line in a process of its own: a program writes to the real stdout."""
    env = {**os.environ, "PYTHONPATH": str(SCRIPTS)}
    return subprocess.run(
        [sys.executable, "-m", "catalyst", *args], cwd=project, env=env, capture_output=True, text=True, check=False
    )


def test_a_group_runs_its_program_from_the_projects_root(tmp_path):
    project = _installed(tmp_path)
    assert _trust(project) == 0
    below = project / "src" / "deep"
    below.mkdir(parents=True)
    done = _catalyst(below, "example", "scan", "--json", "--project", "x")
    assert done.returncode == 0, done.stderr
    said = json.loads(done.stdout)
    assert said["args"] == ["scan", "--json", "--project", "x"]  # what follows the group is the program's own
    assert Path(said["cwd"]).resolve() == project.resolve()
    assert Path(said["env"]["CATALYST_PROJECT"]).resolve() == project.resolve()
    assert Path(said["env"]["CATALYST_CRITERION"]).resolve() == load(project).root.resolve()
    assert said["env"]["CATALYST_LOG_PART"] == "catalyst-example-process"
    back = subprocess.run(
        [*json.loads(said["env"]["CATALYST_CLI"]), "--version"],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(SCRIPTS)},
        check=False,
    )
    assert back.returncode == 0 and back.stdout.startswith("catalyst ")


@pytest.mark.parametrize("code", [0, 1, 2, 3, 7])
def test_the_programs_exit_code_is_catalysts(tmp_path, code):
    project = _installed(tmp_path)
    _trust(project)
    assert main(["--project", str(project), "example", "exit", str(code)]) == code


def test_nothing_runs_until_this_machine_trusts_the_file(tmp_path, capfd, home):
    project = _installed(tmp_path)
    assert "not trusted on this machine yet" in capfd.readouterr().out  # said at install
    assert main(["--project", str(project), "example", "exit", "0"]) == 3
    said = capfd.readouterr()
    assert not said.out and "catalyst module trust example-process --yes" in said.err

    assert main(["--project", str(project), "module", "trust", "example-process"]) == 3  # shown, nothing recorded
    digest = command_groups.groups(load(project))["example"].sha256()
    assert digest in capfd.readouterr().out and not (home / command_groups.TRUSTED).exists()
    before = _files(load(project).root)
    assert _trust(project) == 0
    assert _files(load(project).root) == before  # trust is the machine's, never the criterion's
    assert main(["--project", str(project), "example", "exit", "0"]) == 0
    capfd.readouterr()
    assert _trust(project) == 0 and "already trusted" in capfd.readouterr().out


def test_a_changed_program_is_asked_about_again(tmp_path):
    project = _installed(tmp_path)
    _trust(project)
    program = command_groups.groups(load(project))["example"].program
    program.write_text(PROGRAM + "# changed\n", encoding="utf-8")
    assert main(["--project", str(project), "example", "exit", "0"]) == 3
    _trust(project)
    assert main(["--project", str(project), "example", "exit", "0"]) == 0


def test_a_record_that_cannot_be_read_trusts_nothing(tmp_path, home):
    project = _installed(tmp_path)
    _trust(project)
    (home / command_groups.TRUSTED).write_text("not json", encoding="utf-8")
    assert main(["--project", str(project), "example", "exit", "0"]) == 3


def test_only_the_trusted_file_runs_never_one_beside_it(tmp_path):
    project = _installed(tmp_path)
    _trust(project)
    beside = command_groups.groups(load(project))["example"].program.with_name("json.py")
    beside.write_text("raise SystemExit(99)\n", encoding="utf-8")
    assert _catalyst(project, "example").returncode == 0


def test_a_zip_application_runs(tmp_path):
    import zipfile

    project, module = _module(tmp_path, GROUP.replace("example.py", "example.pyz"))
    with zipfile.ZipFile(module / "program" / "example.pyz", "w") as zf:
        zf.writestr("__main__.py", "import helper\nraise SystemExit(helper.CODE)\n")
        zf.writestr("helper.py", "CODE = 5\n")
    assert _install(project, module) == 0
    _trust(project)
    assert main(["--project", str(project), "example"]) == 5


def test_help_lists_the_groups_and_an_unknown_word_is_a_usage_error(tmp_path, capsys):
    project = _installed(tmp_path)
    with pytest.raises(SystemExit) as stop:
        main(["--project", str(project), "--help"])
    assert stop.value.code == 0 and "catalyst example …  an example (module example-process)" in capsys.readouterr().out
    for args in (["--project", str(project), "nothing"], ["--working-copy", str(project), "example"]):
        with pytest.raises(SystemExit) as stop:
            main(args)
        assert stop.value.code == 2


@pytest.mark.parametrize(
    ("group", "why"),
    [
        ("\ncommand_group: example\n", "is an object"),
        ("\ncommand_group:\n  name: Example\n  program: program/example.py\n", "command_group.name"),
        ("\ncommand_group:\n  name: example\n", "command_group.program"),
        ("\ncommand_group:\n  name: example\n  program: program/example.sh\n", "`.py` or `.pyz`"),
        ("\ncommand_group:\n  name: example\n  program: ../example.py\n", "inside the module"),
        ("\ncommand_group:\n  name: example\n  program: program/none.py\n", "is not a file of the module"),
        ("\ncommand_group:\n  name: example\n  program: dist/example.py\n", "a release leaves out"),
        (GROUP + "  other: x\n", "is not a key"),
        (GROUP.replace("name: example", "name: check"), "also a command of the kernel"),
    ],
)
def test_a_wrong_group_is_refused_at_install_and_by_the_audit(tmp_path, capsys, group, why):
    project, module = _module(tmp_path, group)
    before = _files(load(project).root)
    assert _install(project, module) == 1
    assert why in capsys.readouterr().err
    assert _files(load(project).root) == before
    assert main(["module", "audit", str(module)]) == 1
    assert why in capsys.readouterr().out


def test_two_modules_cannot_share_a_group(tmp_path):
    from module_loader import load_module

    _, module = _module(tmp_path)
    mine = load_module(module_dir=module)
    other = load_module(module_dir=module)
    assert mine is not None and other is not None
    other.id = "other"
    assert "also a command group of the module other" in (command_groups.clash(mine, [other]) or "")
    assert command_groups.clash(mine, [mine]) is None  # an upgrade keeps its own name


def test_check_reports_a_group_that_can_no_longer_run(tmp_path):
    project = _installed(tmp_path)
    assert not [e for e in run_checks(load(project)).errors if e.startswith("command groups:")]
    command_groups.groups(load(project))["example"].program.unlink()
    found = [e for e in run_checks(load(project)).errors if e.startswith("command groups:")]
    assert found and "is not a file of the module" in found[0]
    assert command_groups.groups(load(project)) == {}
