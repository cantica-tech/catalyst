"""`catalyst.toml`'s two layouts, flat and in sections (REQ-000143, fw-STRUCTURE-000042)."""

import datetime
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
# A value for every key the format lists, each unlike the others.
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
# What no catalyst knows, and a planned table (fw-STRUCTURE-000032), for either layout.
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
    """A project whose criterion is in the home store, and its `catalyst.toml`, flat."""
    return _to_home(make_project(tmp_path / "w"))


def _to_home(project: Path) -> tuple[Path, Path]:
    """`project`, made with its criterion inside it and a legacy pointer, moved to the home store: it and its
    `catalyst.toml`, flat."""
    legacy = pf.find(project)
    data = json.loads(legacy.read_text(encoding="utf-8"))
    target = pf.home_criterion(data["project_name"])
    target.parent.mkdir(parents=True)
    shutil.move(str(project / ".criterion"), target)
    legacy.unlink()
    pf.write(project / pf.NAME, data, sectioned=False)
    for repo in (project, target):
        if not (repo / ".git").exists():
            _git(repo, "init", "-q", "-b", "main")
    return project, project / pf.NAME


def _to_sections(toml: Path) -> None:
    pf.write(toml, pf.read(toml), sectioned=True)


# --- reading (FR-000611) -------------------------------------------------------------------
def test_every_key_reads_the_same_in_both_layouts(tmp_path):
    assert set(FLAT) == {key for key, *_ in pf.KEYS}  # a new key needs its place, and its line here
    assert set(pf.SECTIONS) == set(FLAT) - {"format"}
    (tmp_path / "flat").mkdir()
    pf.write(tmp_path / "flat" / pf.NAME, FLAT, sectioned=False)
    assert pf.read_dir(tmp_path / "flat") == FLAT
    _write(tmp_path, SECTIONED)
    assert pf.read_dir(tmp_path) == FLAT


def test_format_does_not_decide_the_layout(tmp_path):
    assert pf.read(_write(tmp_path, 'format = "1.0"\nproject_name = "app"\n'))["project_name"] == "app"
    assert pf.read(_write(tmp_path, 'format = "1.0-rc"\n[project]\nname = "app"\n'))["project_name"] == "app"


@pytest.mark.parametrize(
    "text",
    [
        'embed_origins = "https://a.example, https://b.example"\n',
        'embed_origins = ["https://a.example", "https://b.example"]\n',
        '[project]\nname = "app"\n[serve]\nembed_origins = "https://a.example, https://b.example"\n',
        '[project]\nname = "app"\n[serve]\nembed_origins = ["https://a.example", "https://b.example"]\n',
    ],
)
def test_origins_read_the_same_as_an_array_or_a_string(tmp_path, text):
    from catalyst.serve import deployment_origins

    _write(tmp_path, text)
    assert deployment_origins(tmp_path) == ("https://a.example", "https://b.example")


def test_a_deployment_is_found_and_checked_the_same_in_both_layouts(tmp_path, capsys):
    project, toml = _homed(tmp_path)

    def seen() -> tuple:
        code = main(["--project", str(project), "where", "--json"])
        where = json.loads(capsys.readouterr().out)
        checked = main(["--project", str(project), "check", "--json"])
        report = json.loads(capsys.readouterr().out)
        return code, where, checked, [e for e in report["errors"] if "unjournaled" not in e]

    flat = seen()
    _to_sections(toml)
    assert "project" in _toml(toml) and "project_name" not in _toml(toml)
    assert seen() == flat and flat[0] == 0


# --- writing (FR-000612) -------------------------------------------------------------------
@pytest.mark.parametrize("sectioned", [False, True])
def test_a_write_keeps_the_layout_and_what_it_does_not_know(tmp_path, sectioned):
    extra = "[project]\n" if sectioned else ""
    text = (
        SECTIONED.replace(extra, extra + 'motto = "ours"\n') if sectioned else 'project_name = "app"\nmotto = "ours"\n'
    )
    toml = _write(tmp_path, text + UNKNOWN)
    before = _toml(toml)
    data = pf.read(toml)
    data.update({"kernel_version": "1.2.3", "criterion_branch": "other"})
    pf.write(toml, data)
    after = _toml(toml)
    assert ("project" in after) is sectioned and ("project_name" in after) is not sectioned
    if sectioned:
        before["catalyst"]["kernel"], before["criterion"]["branch"] = "1.2.3", "other"
    else:
        before.update({"kernel_version": "1.2.3", "criterion_branch": "other"})
    assert after == before
    assert pf.read(toml)["kernel_version"] == "1.2.3"


def test_a_new_file_is_written_in_sections(tmp_path):
    """Its header names the key as the sections do, and it holds the values of the file written out above."""
    toml = tmp_path / pf.NAME
    pf.write(toml, FLAT)
    text = toml.read_text(encoding="utf-8")
    assert _toml(toml) == tomllib.loads(SECTIONED) and pf.read(toml) == FLAT
    assert "projects/<name>/criterion" in text and "project_name" not in text


@pytest.mark.parametrize("sectioned", [False, True])
def test_a_key_taken_out_is_gone(tmp_path, sectioned):
    toml = _write(tmp_path, SECTIONED if sectioned else pf.dumps_toml(FLAT))
    data = pf.read(toml)
    del data["workspace"]
    pf.write(toml, data)
    assert pf.read(toml) == {k: v for k, v in FLAT.items() if k != "workspace"}


@pytest.mark.parametrize("sectioned", [False, True])
def test_the_commands_that_write_the_file_keep_it(tmp_path, sectioned):
    """A rename, `workspace init` and `share create`, on a file holding an unknown section and two parts."""
    from catalyst import move, workspace

    project, toml = _homed(tmp_path)
    if sectioned:
        _to_sections(toml)
    toml.write_text(toml.read_text(encoding="utf-8") + UNKNOWN, encoding="utf-8")

    def kept() -> bool:
        data, unknown = _toml(toml), tomllib.loads(UNKNOWN)
        return {k: data.get(k) for k in unknown} == unknown and ("project" in data) is sectioned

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


@pytest.mark.parametrize("sectioned", [False, True])
def test_a_sync_and_a_module_install_keep_it(tmp_path, sectioned):
    """`sync apply` and `module install` on a file holding an unknown section and two parts: only the kernel's
    version, the module and the date change."""
    from test_catalyst_module_install import _bare
    from test_catalyst_sync import _release

    made, module = _bare(tmp_path)
    project, toml = _to_home(made)
    if sectioned:
        _to_sections(toml)
    toml.write_text(toml.read_text(encoding="utf-8") + UNKNOWN, encoding="utf-8")
    deployed = pf.read(toml)["kernel_version"]
    base, new = _release(tmp_path, deployed), _release(tmp_path, "9.9.9")

    def run(*args: str) -> tuple[dict, dict]:
        """The file before and after the command, in its own layout, without the date the command stamps."""
        before = _toml(toml)
        assert main(["--project", str(project), *args]) == 0
        after = _toml(toml)
        for data in (before, after):
            (data["project"] if sectioned else data).pop("updated", None)
        return before, after

    before, after = run("module", "install", str(module), "--kernel", str(ROOT / "framework" / "kernel"))
    assert "module" not in (before["catalyst"] if sectioned else before)
    (before["catalyst"] if sectioned else before)["module"] = "example-process"
    assert after == before and load(project).module.id == "example-process"

    before, after = run("sync", "apply", "--kernel", str(new), "--base-kernel", str(base))
    if sectioned:
        before["catalyst"]["kernel"] = "9.9.9"
    else:
        before["kernel_version"] = "9.9.9"
    assert after == before and pf.read(toml)["updated"] == datetime.date.today().isoformat()


def test_the_machine_profile_keeps_its_tables(tmp_path):
    from catalyst import profile

    data = {"repository": "git", "repositories": {"mine": "git@example.com:mine.git"}}
    assert profile.read(profile.write(data, tmp_path / "profile.toml")) == data


# --- sharing without a flag (FR-000613) ----------------------------------------------------
@pytest.mark.parametrize("sectioned", [False, True])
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
def test_the_sharing_driver_ignores_repoed(tmp_path, keys, remote, driver, sectioned):
    project, toml = _homed(tmp_path)
    data = {**pf.read(toml), **keys}
    toml.write_text(pf.dumps_toml(pf._in_sections(data) if sectioned else data), encoding="utf-8")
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
def test_the_ci_workflow_reads_both_layouts(tmp_path):
    text = (ROOT / ".github" / "workflows" / "deployment-rules.yml").read_text(encoding="utf-8")
    snippets = re.findall(r"read -r name url branch < <\(python3 -c '\n(.*?)'\)\n", text, re.S)
    assert len(snippets) == 2 and text.count("read -r name url branch") == 2
    flat = {k: v for k, v in FLAT.items() if k != "criterion_branch"}
    for snippet in snippets:
        code = re.sub(r"^ {10}", "", snippet, flags=re.M)
        for layout, branch in (
            (pf.dumps_toml(FLAT), "shared"),
            (SECTIONED, "shared"),
            (pf.dumps_toml(flat), "criterion"),
        ):
            _write(tmp_path, layout)
            out = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True, check=True)
            assert out.stdout.split() == ["app", "git@example.com:app/criterion.git", branch]


# --- the migration (FR-000614) -------------------------------------------------------------
def _migrate(project: Path, *args: str) -> int:
    return main(["--project", str(project), "migrate", *args])


def _installed(tmp_path: Path) -> tuple[Path, Path]:
    """An installed deployment moved to the home store by `migrate`, and its `catalyst.toml`, made flat again."""
    from catalyst import migrate
    from test_catalyst_sync import _deployment

    project, _ = _deployment(tmp_path)
    migrate.apply(project, None, "ada", ["to the home store"], runtime=False)
    toml = project / pf.NAME
    assert "project" in _toml(toml)  # a moved legacy pointer gets sections
    pf.write(toml, pf.read(toml), sectioned=False)
    return project, toml


def test_a_flat_file_is_offered_sections_and_converted_only_when_asked(tmp_path, capsys):
    project, toml = _installed(tmp_path)
    flat = toml.read_text(encoding="utf-8")
    assert _migrate(project) == 0
    out = capsys.readouterr().out
    assert "you   sections" in out and "0.139.0 or later" in out and "--apply --sections" in out
    assert _migrate(project, "--apply", "--as", "ada") == 0
    assert toml.read_text(encoding="utf-8") == flat
    capsys.readouterr()
    assert _migrate(project, "--sections") == 1
    assert "--sections goes with --apply" in capsys.readouterr().err
    assert toml.read_text(encoding="utf-8") == flat


def test_a_converted_file_reads_the_same_is_journaled_not_committed_and_converted_once(tmp_path, capsys):
    from catalyst_fixtures import journal_entries

    project, toml = _installed(tmp_path)
    data = {**FLAT, **pf.read(toml), "embed_origins": "https://a.example,https://b.example"}
    toml.write_text(
        "# ours\n" + pf.dumps_toml({**data, "repoed": True, "catalyst_repo": "app/criterion"}) + UNKNOWN,
        encoding="utf-8",
    )
    _git(project, "add", pf.NAME)
    _git(project, "commit", "-q", "-m", "chore: flat")
    root = load(project).root
    before = journal_entries(root)
    assert _migrate(project) == 0
    assert "1 comment line(s) are not kept" in capsys.readouterr().out
    assert _migrate(project, "--apply", "--sections", "--as", "ada", "--json") == 0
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
    toml.write_text(pf.dumps_toml({**data, "repoed": True}), encoding="utf-8")
    _git(load(project).root, "remote", "add", "origin", str(tmp_path / "remote.git"))
    assert _migrate(project, "--apply", "--sections", "--as", "ada") == 0
    assert "project" in _toml(toml) and pf.read(toml) == {k: v for k, v in data.items() if k not in pf.REMOVED_KEYS}
