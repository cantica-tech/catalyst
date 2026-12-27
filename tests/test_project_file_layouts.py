"""`catalyst.toml` in sections, and the old, flat layout only its conversion reads (REQ-000143, fw-STRUCTURE-000042)."""

import datetime
import importlib.util
import io
import json
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

import project_file as pf
from catalyst.__main__ import main
from catalyst.deployment import load
from catalyst.store import share_driver
from catalyst_fixtures import make_project

ROOT = Path(__file__).resolve().parent.parent
# A value for every key the format lists, each unlike the others, by the name `project_file.read` gives it.
FLAT = {
    "project_name": "app",
    "format": "1.0-rc",
    "kernel_version": "0.99.0",
    "module": "example-process",
    "agent": "codex",
    "workspace": "fleet",
    "role_check": "warn",
    "embed_origins": "https://wiki.example.com, http://localhost:3000",
    "analysis_passes": 1,
    "governance": "suspended",
    "share": "serve",
    "share_url": "https://serve.example",
    "product_provider": "forgejo",
    "product_provider_api": "http://localhost:3000/api/v1",
    "criterion_provider": "gitlab",
    "criterion_provider_api": "https://gitlab.example/api/v4",
    "catalyst_repo_url": "git@example.com:app/criterion.git",
    "criterion_branch": "shared",
    "created_by": "Ada Lovelace",
    "created": "2026-09-28",
    "updated": "2026-09-29",
    "journal_since": "",
    "strict_journal": True,
}
SECTIONED = """\
format = "1.0-rc"

[project]
name = "app"
workspace = "fleet"
created = "2026-09-28"
created_by = "Ada Lovelace"
updated = "2026-09-29"

[catalyst]
kernel = "0.99.0"
module = "example-process"
agent = "codex"

[criterion]
url = "git@example.com:app/criterion.git"
branch = "shared"
provider = "gitlab"
provider_api = "https://gitlab.example/api/v4"
share = "serve"
server = "https://serve.example"

[product]
provider = "forgejo"
provider_api = "http://localhost:3000/api/v1"

[journal]
since = ""
strict = true

[policy]
enforcement = "suspended"
role_check = "warn"
analysis_passes = 1

[serve]
embed_origins = ["https://wiki.example.com", "http://localhost:3000"]
"""
# What no catalyst knows, and a planned table (fw-STRUCTURE-000032).
UNKNOWN = """
[parts.api]
paths = ["services/api/**"]
criterion = "app"

[parts."web ui"]
paths = ["web/**"]

[theirs]
since = 2026-01-02
nested = [{ a = 1, b = "x" }]
"""


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=ada", "-c", "user.email=ada@example.com", *args], check=True
    )


def _toml(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _write(directory: Path, text: str) -> Path:
    path = directory / pf.NAME
    path.write_text(text, encoding="utf-8")
    return path


def _homed(tmp_path: Path) -> tuple[Path, Path]:
    """A project whose criterion is in the home store, and its `catalyst.toml`."""
    return _to_home(make_project(tmp_path / "w"))


def _to_home(project: Path) -> tuple[Path, Path]:
    """`project`, made with its criterion inside it and a legacy pointer, moved to the home store: it and its
    `catalyst.toml`."""
    legacy = pf.find(project)
    data = json.loads(legacy.read_text(encoding="utf-8"))
    target = pf.home_criterion(data["project_name"])
    target.parent.mkdir(parents=True)
    shutil.move(str(project / ".criterion"), target)
    legacy.unlink()
    pf.write(project / pf.NAME, data)
    for repo in (project, target):
        if not (repo / ".git").exists():
            _git(repo, "init", "-q", "-b", "main")
    return project, project / pf.NAME


def _to_flat(toml: Path) -> str:
    """Write `toml` in the old layout, as a catalyst before 0.140.0 did; its text."""
    toml.write_text(pf.dumps_toml(pf.read(toml)), encoding="utf-8")
    return toml.read_text(encoding="utf-8")


# --- reading -------------------------------------------------------------------
def test_every_key_is_read_from_its_section(tmp_path):
    assert set(FLAT) == {key for key, *_ in pf.KEYS}  # a new key needs its place, and its line here
    assert set(pf.SECTIONS) == set(FLAT) - {"format"}
    _write(tmp_path, SECTIONED)
    assert pf.read_dir(tmp_path) == FLAT


@pytest.mark.parametrize(
    "text",
    [
        pf.dumps_toml(FLAT),
        'format = "1.0"\nproject_name = "app"\n',
        'name = "app"\n',
        'workspace = "fleet"\n[project]\nname = "app"\n',  # one key left behind is not half-read
    ],
)
def test_the_old_layout_is_refused_and_read_only_for_its_conversion(tmp_path, text):
    toml = _write(tmp_path, text)
    with pytest.raises(pf.OldLayoutError) as refused:
        pf.read_dir(tmp_path)
    assert str(toml) in str(refused.value) and "catalyst migrate --apply" in str(refused.value)
    assert pf.is_flat(toml)
    with pf.old_layout_accepted():
        assert pf.project_name(pf.read(toml)) == "app"
    with pytest.raises(pf.OldLayoutError):  # and refused again afterwards
        pf.read(toml)


@pytest.mark.parametrize(
    "text", [SECTIONED, SECTIONED + UNKNOWN, '[project]\nname = "app"\nmotto = "ours"\n', "", "theirs = 1\n"]
)
def test_a_file_without_the_old_keys_is_not_taken_for_one(tmp_path, text):
    toml = _write(tmp_path, text)
    assert not pf.is_flat(toml)
    pf.read(toml)


@pytest.mark.parametrize(
    "text",
    [
        '[project]\nname = "app"\n[serve]\nembed_origins = "https://a.example, https://b.example"\n',
        '[project]\nname = "app"\n[serve]\nembed_origins = ["https://a.example", "https://b.example"]\n',
    ],
)
def test_origins_read_the_same_as_an_array_or_a_string(tmp_path, text):
    from catalyst.serve import deployment_origins

    _write(tmp_path, text)
    assert deployment_origins(tmp_path) == ("https://a.example", "https://b.example")


@pytest.mark.parametrize(
    ("command", "code"),
    [
        (("where", "--json"), 4),
        (("open",), 4),
        (("check",), 1),  # a failed check, never a skipped one
        (("validate",), 4),
        (("move", "--name", "renamed"), 4),
        (("share", "status"), 4),
    ],
)
def test_every_other_command_refuses_the_old_layout_and_says_what_converts_it(tmp_path, capsys, command, code):
    project, toml = _homed(tmp_path)
    flat = _to_flat(toml)
    capsys.readouterr()
    assert main(["--project", str(project), *command]) == code
    said = capsys.readouterr()
    assert "catalyst migrate --apply" in said.out + said.err
    assert toml.read_text(encoding="utf-8") == flat


def test_the_hooks_say_a_project_is_in_the_old_layout(tmp_path, capsys, monkeypatch):
    """The session starts and the commit lands, each told; a stop is blocked, as when the criterion is missing."""
    project, toml = _homed(tmp_path)
    _to_flat(toml)
    message = tmp_path / "message"
    message.write_text("chore: x\n", encoding="utf-8")
    monkeypatch.chdir(project)
    monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
    capsys.readouterr()
    for command, code in ((("start", "--quiet"), 0), (("commit-msg", str(message)), 0), (("stop",), 2)):
        assert main(["--project", str(project), "hook", *command]) == code, command
        said = capsys.readouterr()
        assert "catalyst migrate --apply" in said.out + said.err, command


def test_the_runtime_is_managed_beside_a_project_in_the_old_layout(tmp_path, capsys):
    project, toml = _homed(tmp_path)
    _to_flat(toml)
    capsys.readouterr()
    assert main(["--project", str(project), "runtime", "status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["criterion"] is None


def test_the_launcher_and_the_mcp_server_still_find_a_project_in_the_old_layout(tmp_path):
    """They hand a project to its own catalyst, which may be one that wrote the file flat."""
    from catalyst import mcp, runtime

    project, toml = _homed(tmp_path)
    _to_flat(toml)
    script = tmp_path / "launcher.py"
    script.write_text(runtime.LAUNCHER.removesuffix("main()\n"), encoding="utf-8")
    spec = importlib.util.spec_from_file_location("launcher", script)
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    with pf.old_layout_accepted():
        name = pf.project_name(pf.read(toml))
        assert mcp.Server(io.StringIO(), io.StringIO(), project).deployment(ask_roots=False) is not None
    assert launcher.project_name(project) == (name, True)


def test_an_agents_upgrade_starts_on_the_old_layout_and_no_other_run_does(tmp_path, monkeypatch, capsys):
    """The upgrade converts the file, so it must start on it (BUG-000109); anything else is told how to convert it."""
    from catalyst import run as runs

    project, toml = _homed(tmp_path)
    commands = "- `/check-rules` — check.\n- `/sync-framework [<version>]` — upgrade.\n"
    (load(project).root / "CODE-OF-CONDUCT.md").write_text(f"## 4. Slash commands\n\n{commands}", encoding="utf-8")
    _to_flat(toml)
    asked: list[str] = []

    def no_agent(agent, command="", criterion=None):
        asked.append(command)
        raise runs.RunError("no agent here")

    monkeypatch.setattr(runs, "adapter_for", no_agent)
    assert main(["--project", str(project), "agent", "run", "--agent", "copilot", "sync-framework", "1.0.0"]) == 1
    assert asked == ["sync-framework"] and "no agent here" in capsys.readouterr().err

    assert main(["--project", str(project), "agent", "run", "--agent", "copilot", "check-rules"]) == 4
    assert asked == ["sync-framework"] and "old layout" in capsys.readouterr().err


# --- writing -------------------------------------------------------------------
def test_a_write_keeps_what_it_does_not_know(tmp_path):
    toml = _write(tmp_path, SECTIONED.replace("[project]\n", '[project]\nmotto = "ours"\n') + UNKNOWN)
    before = _toml(toml)
    data = pf.read(toml)
    data.update({"kernel_version": "1.2.3", "criterion_branch": "other"})
    pf.write(toml, data)
    before["catalyst"]["kernel"], before["criterion"]["branch"] = "1.2.3", "other"
    assert _toml(toml) == before
    assert pf.read(toml)["kernel_version"] == "1.2.3"


def test_a_new_file_is_written_in_sections(tmp_path):
    """Its header names the key as the sections do, and it holds the values of the file written out above."""
    toml = tmp_path / pf.NAME
    pf.write(toml, FLAT)
    text = toml.read_text(encoding="utf-8")
    assert _toml(toml) == tomllib.loads(SECTIONED) and pf.read(toml) == FLAT
    assert "projects/<name>/criterion" in text and "project_name" not in text


def test_a_key_taken_out_is_gone(tmp_path):
    toml = _write(tmp_path, SECTIONED)
    data = pf.read(toml)
    del data["workspace"]
    pf.write(toml, data)
    assert pf.read(toml) == {k: v for k, v in FLAT.items() if k != "workspace"}


def test_the_commands_that_write_the_file_keep_it(tmp_path):
    """A rename, `workspace init` and `share create`, on a file holding an unknown section and two parts."""
    from catalyst import move, workspace

    project, toml = _homed(tmp_path)
    toml.write_text(toml.read_text(encoding="utf-8") + UNKNOWN, encoding="utf-8")

    def kept() -> bool:
        data, unknown = _toml(toml), tomllib.loads(UNKNOWN)
        return {k: data.get(k) for k in unknown} == unknown and "project" in data

    move.rename(project, "renamed")
    assert kept() and pf.read(toml)["project_name"] == "renamed"
    file = tmp_path / "fleet.code-workspace"
    file.write_text(json.dumps({"folders": [{"path": str(project)}]}), encoding="utf-8")
    workspace.init(file, ROOT / "framework" / "kernel", "Ada Lovelace", "ada")
    assert kept() and pf.read(toml)["workspace"] == "fleet"
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    assert main(["--project", str(project), "share", "create", str(remote), "--yes"]) == 0
    assert kept() and pf.read(toml)["catalyst_repo_url"] == str(remote) and "repoed" not in pf.read(toml)


def test_a_sync_and_a_module_install_keep_it(tmp_path):
    """`sync apply` and `module install` on a file holding an unknown section and two parts: only the kernel's
    version, the module and the date change."""
    from test_catalyst_module_install import _bare
    from test_catalyst_sync import _release

    made, module = _bare(tmp_path)
    project, toml = _to_home(made)
    toml.write_text(toml.read_text(encoding="utf-8") + UNKNOWN, encoding="utf-8")
    deployed = pf.read(toml)["kernel_version"]
    base, new = _release(tmp_path, deployed), _release(tmp_path, "9.9.9")

    def run(*args: str) -> tuple[dict, dict]:
        """The file before and after the command, without the date the command stamps."""
        before = _toml(toml)
        assert main(["--project", str(project), *args]) == 0
        after = _toml(toml)
        for data in (before, after):
            data["project"].pop("updated", None)
        return before, after

    before, after = run("module", "install", str(module), "--kernel", str(ROOT / "framework" / "kernel"))
    assert "module" not in before["catalyst"]
    before["catalyst"]["module"] = "example-process"
    assert after == before and load(project).module.id == "example-process"

    before, after = run("sync", "apply", "--kernel", str(new), "--base-kernel", str(base))
    before["catalyst"]["kernel"] = "9.9.9"
    assert after == before and pf.read(toml)["updated"] == datetime.date.today().isoformat()


def test_a_sync_converts_a_file_in_the_old_layout(tmp_path, capsys):
    """Shown by the plan, taken by `apply`, once; a file that contradicts itself stops it before anything changes."""
    from test_catalyst_sync import _release

    project, toml = _installed(tmp_path)
    data = pf.read(toml)
    root, flat = load(project).root, _to_flat(toml)
    deployed = data["kernel_version"]
    base, new = _release(tmp_path, deployed), _release(tmp_path, "9.9.9")

    def sync(what: str) -> tuple[int, str]:
        capsys.readouterr()
        args = ["--project", str(project), "sync", what, "--kernel", str(new), "--base-kernel", str(base)]
        code = main(args + (["--as", "ada"] if what == "apply" else []))
        said = capsys.readouterr()
        return code, said.out + said.err

    toml.write_text(pf.dumps_toml({**data, "repoed": True}).replace("catalyst_repo_url", "other_url"), encoding="utf-8")
    broken = toml.read_text(encoding="utf-8")
    code, said = sync("plan")
    assert code == 0 and "conflict  project-file" in said
    code, said = sync("apply")
    assert code == 1 and "no git remote" in said
    assert toml.read_text(encoding="utf-8") == broken
    assert (root / "version.txt").read_text(encoding="utf-8").strip() == deployed

    toml.write_text(flat, encoding="utf-8")
    code, said = sync("plan")
    assert code == 0 and "written in sections" in said and toml.read_text(encoding="utf-8") == flat
    assert sync("apply")[0] == 0
    today = datetime.date.today().isoformat()
    assert pf.read(toml) == {**data, "kernel_version": "9.9.9", "updated": today}
    assert "project-file" not in sync("plan")[1]


def test_the_machine_profile_keeps_its_tables(tmp_path):
    from catalyst import profile

    data = {"repository": "git", "repositories": {"mine": "git@example.com:mine.git"}}
    assert profile.read(profile.write(data, tmp_path / "profile.toml")) == data


# --- sharing without a flag (FR-000613) ----------------------------------------------------
@pytest.mark.parametrize(
    ("keys", "remote", "driver"),
    [
        ({}, False, "local"),
        ({"repoed": True}, False, "local"),
        ({"repoed": False, "catalyst_repo_url": "git@example.com:c.git"}, False, "git"),
        ({"repoed": False}, True, "git"),
        ({"share": "serve", "share_url": "https://serve.example"}, False, "serve"),
        ({"share": "local", "catalyst_repo_url": "git@example.com:c.git"}, False, "local"),
    ],
)
def test_the_sharing_driver_ignores_repoed(tmp_path, keys, remote, driver):
    project, toml = _homed(tmp_path)
    data = {**pf.read(toml), **keys}
    toml.write_text(pf.dumps_sections(data), encoding="utf-8")
    dep = load(project)
    if remote:
        _git(dep.root, "remote", "add", "origin", "git@example.com:c.git")
    assert share_driver(dep) == driver


@pytest.mark.parametrize("name", [pf.NAME, "app.catalyst"])
def test_the_removed_keys_are_never_written(tmp_path, name):
    path = tmp_path / name
    pf.write(path, {"project_name": "app", "repoed": True, "catalyst_repo": "app-criterion"})
    assert pf.read(path) == {"project_name": "app"}


# --- the other readers (FR-000615, catalyst's own CI) --------------------------------------
def test_the_ci_workflow_reads_the_project_file(tmp_path):
    text = (ROOT / ".github" / "workflows" / "deployment-rules.yml").read_text(encoding="utf-8")
    snippets = re.findall(r"read -r name url branch < <\(python3 -c '\n(.*?)'\)\n", text, re.S)
    assert len(snippets) == 2 and text.count("read -r name url branch") == 2
    no_branch = {k: v for k, v in FLAT.items() if k != "criterion_branch"}
    for snippet in snippets:
        code = re.sub(r"^ {10}", "", snippet, flags=re.M)
        for file, branch in ((SECTIONED, "shared"), (pf.dumps_sections(no_branch), "criterion")):
            _write(tmp_path, file)
            out = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True, check=True)
            assert out.stdout.split() == ["app", "git@example.com:app/criterion.git", branch]


# --- the migration (FR-000614) -------------------------------------------------------------
def _migrate(project: Path, *args: str) -> int:
    return main(["--project", str(project), "migrate", *args])


def _installed(tmp_path: Path) -> tuple[Path, Path]:
    """An installed deployment moved to the home store by `migrate`, and its `catalyst.toml`, in sections."""
    from catalyst import migrate
    from test_catalyst_sync import _deployment

    project, _ = _deployment(tmp_path)
    migrate.apply(project, None, "ada", ["to the home store"], runtime=False)
    toml = project / pf.NAME
    assert "project" in _toml(toml)  # a moved legacy pointer gets sections
    return project, toml


def test_a_flat_file_is_planned_and_converted_by_a_plain_apply(tmp_path, capsys):
    project, toml = _installed(tmp_path)
    data = pf.read(toml)
    flat = _to_flat(toml)
    assert _migrate(project) == 0
    assert "auto  sections" in capsys.readouterr().out and toml.read_text(encoding="utf-8") == flat
    assert _migrate(project, "--apply", "--as", "ada") == 0
    assert "project" in _toml(toml) and pf.read(toml) == data
    capsys.readouterr()
    assert _migrate(project, "--sections") == 1
    assert "--sections goes with --apply" in capsys.readouterr().err


def test_a_key_left_behind_is_put_in_its_section(tmp_path, capsys):
    project, toml = _installed(tmp_path)
    data, text = pf.read(toml), toml.read_text(encoding="utf-8")
    toml.write_text('role_check = "warn"\n' + text, encoding="utf-8")
    assert _migrate(project, "--apply", "--as", "ada") == 0
    assert pf.read(toml) == {**data, "role_check": "warn"} and "role_check" not in _toml(toml)
    toml.write_text('project_name = "other"\n' + text, encoding="utf-8")
    capsys.readouterr()
    assert _migrate(project, "--apply", "--as", "ada") == 1
    assert "`project_name` at the top and `name` in [project] differ" in capsys.readouterr().err


def test_a_converted_file_reads_the_same_is_journaled_not_committed_and_converted_once(tmp_path, capsys):
    from catalyst_fixtures import journal_entries

    project, toml = _installed(tmp_path)
    root = load(project).root
    data = {**FLAT, **pf.read(toml), "embed_origins": "https://a.example,https://b.example"}
    toml.write_text(
        "# ours\n" + pf.dumps_toml({**data, "repoed": True, "catalyst_repo": "app/criterion"}) + UNKNOWN,
        encoding="utf-8",
    )
    _git(project, "add", pf.NAME)
    _git(project, "commit", "-q", "-m", "chore: flat")
    before = journal_entries(root)
    assert _migrate(project) == 0
    assert "1 comment line(s) are not kept" in capsys.readouterr().out
    assert _migrate(project, "--apply", "--as", "ada", "--json") == 0
    ran = json.loads(capsys.readouterr().out)
    assert [s["taken"] for s in ran["steps"] if s["kind"] == "sections"] == [True]
    unknown = tomllib.loads(UNKNOWN)
    want = {**data, **unknown, "embed_origins": "https://a.example, https://b.example"}
    assert "project" in _toml(toml) and pf.read(toml) == want
    (entry,) = journal_entries(root)[len(before) :]
    assert entry["command"] == "catalyst migrate" and pf.NAME in json.dumps(entry)
    status = subprocess.run(
        ["git", "-C", str(project), "status", "--short"], capture_output=True, text=True, check=True
    )
    assert f" M {pf.NAME}" in status.stdout

    text, count = toml.read_text(encoding="utf-8"), len(journal_entries(root))
    assert _migrate(project, "--apply", "--sections", "--as", "ada") == 0
    assert toml.read_text(encoding="utf-8") == text and len(journal_entries(root)) == count


@pytest.mark.parametrize(
    ("extra", "said"),
    [
        ({"repoed": True}, "no git remote"),
        (
            {"catalyst_repo": "app/other", "catalyst_repo_url": "git@example.com:app/criterion.git"},
            "keep the right one",
        ),
        ({"project": "x"}, "`project` would read differently"),
    ],
)
def test_a_file_that_contradicts_itself_is_reported_and_left(tmp_path, capsys, extra, said):
    project, toml = _installed(tmp_path)
    data = {k: v for k, v in pf.read(toml).items() if k not in ("catalyst_repo_url", "repoed", "catalyst_repo")}
    toml.write_text(pf.dumps_toml({**data, **extra}), encoding="utf-8")
    flat = toml.read_text(encoding="utf-8")
    assert _migrate(project) == 0
    assert said in capsys.readouterr().out
    assert _migrate(project, "--apply", "--sections", "--as", "ada") == 1
    assert said in capsys.readouterr().err
    assert toml.read_text(encoding="utf-8") == flat


def test_repoed_with_a_git_remote_is_no_contradiction(tmp_path):
    project, toml = _installed(tmp_path)
    data = {k: v for k, v in pf.read(toml).items() if k != "catalyst_repo_url"}
    root = load(project).root
    toml.write_text(pf.dumps_toml({**data, "repoed": True}), encoding="utf-8")
    _git(root, "remote", "add", "origin", str(tmp_path / "remote.git"))
    assert _migrate(project, "--apply", "--sections", "--as", "ada") == 0
    assert "project" in _toml(toml) and pf.read(toml) == {k: v for k, v in data.items() if k not in pf.REMOVED_KEYS}
