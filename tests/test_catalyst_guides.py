"""A module's guides (REQ-000132, fw-STRUCTURE-000039): declared in its
`module.yaml`, shipped as versioned templates, rendered once into the
criterion with the deployment's values, served only for the files they
match, and moved to another version only by `catalyst guide migrate`."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

import schema_check
from catalyst import guides, journal, sync
from catalyst.__main__ import main
from catalyst.deployment import load
from catalyst.init import InitError, init
from catalyst_fixtures import journal_entries, write
from test_catalyst_init import KERNEL, request

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")

GUIDES_YAML = """
guides:
  instruction-files:
    version: 1
    applies_to: ["**/*.instructions.md", "**/copilot-instructions.md", "**/AGENTS.md"]
    command: /write-instructions
"""
V1 = "# Writing instruction files for {{agent}} in {{project}}\n\nEvery line must change what {{agent}} does.\n"
V2 = "# Instruction files, {{guide}} v{{version}}\n\nCut what {{agent}} can infer.\n"


def guided_module(base: Path, yaml: str = GUIDES_YAML, v2: bool = False) -> Path:
    """The example module with a guide `instruction-files` (v1, and v2 when asked)."""
    from test_catalyst_init import example_module

    mod = example_module(base)
    with (mod / "module.yaml").open("a", encoding="utf-8") as fh:
        fh.write(yaml)
    write(mod / "guides" / "instruction-files" / "TEMPLATE-GUIDE-INSTRUCTION-FILES-v1.md", V1)
    if v2:
        write(mod / "guides" / "instruction-files" / "TEMPLATE-GUIDE-INSTRUCTION-FILES-v2.md", V2)
    return mod


def _schema(name: str) -> dict:
    return json.loads(
        (Path(__file__).resolve().parents[1] / "spec" / f"{name}.schema.json").read_text(encoding="utf-8")
    )


def _deploy(tmp_path: Path, v2: bool = False):
    req = request(tmp_path, module=guided_module(tmp_path / "mods", v2=v2), agent="claude-code")
    init(req)
    return req


def test_init_renders_the_guide_with_the_deployment_values(tmp_path):
    req = _deploy(tmp_path)
    text = (req.at / "guides" / "instruction-files.md").read_text(encoding="utf-8")
    first, rest = text.split("\n", 1)
    assert first.startswith("<!-- catalyst guide instruction-files v1 from example-process;")
    assert "# Writing instruction files for Claude Code in app" in rest
    assert "{{" not in text
    assert guides.deployed_version(req.at / "guides" / "instruction-files.md") == 1
    assert not (req.project / "guides").exists()  # nothing of a guide in the project (L5)


@pytest.mark.parametrize(
    "path, served",
    [
        ("AGENTS.md", True),
        ("docs/AGENTS.md", True),
        (".github/copilot-instructions.md", True),
        (".github/instructions/python.instructions.md", True),
        ("src/app.py", False),
        ("README.md", False),
        ("docs/AGENTS.md.bak", False),
    ],
)
def test_guide_for_serves_only_the_files_it_matches(tmp_path, monkeypatch, capsys, path, served):
    req = _deploy(tmp_path)
    monkeypatch.chdir(req.project)
    capsys.readouterr()
    assert main(["guide", "for", path]) == 0
    out = capsys.readouterr().out
    assert ("Every line must change what Claude Code does." in out) is served
    if not served:
        assert out == ""
    assert main(["guide", "for", path, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert schema_check.problems(data, _schema("guide-for")) == []
    assert data["path"] == path and [g["name"] for g in data["guides"]] == (["instruction-files"] if served else [])


def test_an_absolute_path_inside_the_project_is_made_relative(tmp_path, monkeypatch, capsys):
    req = _deploy(tmp_path)
    monkeypatch.chdir(req.project / ".")
    capsys.readouterr()
    assert main(["guide", "for", str(req.project / "sub" / "AGENTS.md"), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["path"] == "sub/AGENTS.md" and len(data["guides"]) == 1


def test_list_and_show(tmp_path, monkeypatch, capsys):
    req = _deploy(tmp_path, v2=True)
    monkeypatch.chdir(req.project)
    capsys.readouterr()
    assert main(["guide", "list", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert schema_check.problems(listed, _schema("guide-list")) == []
    [row] = listed["guides"]
    assert row == {
        "name": "instruction-files",
        "module": "example-process",
        "deployed": 1,
        "declared": 1,
        "latest": 2,
        "applies_to": ["**/*.instructions.md", "**/copilot-instructions.md", "**/AGENTS.md"],
        "command": "/write-instructions",
        "path": "guides/instruction-files.md",
    }
    assert main(["guide", "list"]) == 0
    assert "instruction-files  example-process  v1 (v2 available)" in capsys.readouterr().out
    assert main(["guide", "show", "instruction-files"]) == 0
    assert "Every line must change what Claude Code does." in capsys.readouterr().out
    assert main(["guide", "show", "instruction-files", "--json"]) == 0
    assert schema_check.problems(json.loads(capsys.readouterr().out), _schema("guide-show")) == []
    assert main(["guide", "show", "nope"]) == 1
    assert "no guide `nope`" in capsys.readouterr().err


def test_migrate_moves_only_to_a_shipped_version_and_is_journaled(tmp_path, monkeypatch, capsys):
    req = _deploy(tmp_path, v2=True)
    monkeypatch.chdir(req.project)
    capsys.readouterr()
    assert main(["guide", "migrate", "instruction-files", "3", "--as", "ada"]) == 1
    assert "has no v3" in capsys.readouterr().err
    assert main(["guide", "migrate", "instruction-files", "1", "--as", "ada"]) == 1
    assert "already v1" in capsys.readouterr().err
    assert main(["guide", "migrate", "instruction-files", "2", "--as", "ada", "--json"]) == 0
    moved = json.loads(capsys.readouterr().out)
    assert moved == {"guide": "instruction-files", "from": 1, "to": 2}
    assert schema_check.problems(moved, _schema("guide-migrate")) == []
    text = (req.at / "guides" / "instruction-files.md").read_text(encoding="utf-8")
    assert "# Instruction files, instruction-files v2" in text and "Cut what Claude Code can infer." in text
    entry = journal_entries(req.at)[-1]
    assert entry["command"] == "catalyst guide migrate"
    assert entry["artifact"] == "guide instruction-files v1 -> v2"
    assert entry["files"][0]["path"].endswith("guides/instruction-files.md")


def test_sync_renders_a_missing_guide_and_never_overwrites_one(tmp_path):
    req = _deploy(tmp_path)
    project, root = req.project, req.at
    deployed = (root / "version.txt").read_text(encoding="utf-8").strip()
    base = tmp_path / f"kernel-{deployed}"
    shutil.copytree(KERNEL, base)
    (base / "manifest.json").write_text(json.dumps({"version": deployed}), encoding="utf-8")
    target = root / "guides" / "instruction-files.md"
    target.write_text(target.read_text(encoding="utf-8") + "\nkept\n", encoding="utf-8")
    dep = load(project)
    src = sync.Sources(dep, KERNEL, None, base, None)
    plan = sync.plan(dep, src, sync.commands_dir(dep, None))
    assert not [a for a in plan.actions if a.kind == "guide"]  # a deployed guide is never touched
    src.close()
    # a deployment from before the guide: it has none, and that is committed
    subprocess.run(["git", "-C", str(root), "rm", "-q", "-f", "--", "guides/instruction-files.md"], check=True)
    subprocess.run(["git", "-C", str(root), "commit", "-q", "-m", "no guide yet"], check=True)
    dep = load(project)
    src = sync.Sources(dep, KERNEL, None, base, None)
    plan = sync.plan(dep, src, sync.commands_dir(dep, None))
    assert ("guide", ".criterion/guides/instruction-files.md", "add") in {
        (a.kind, a.target, a.change) for a in plan.actions
    }
    _, touched = sync.apply(dep, src, sync.commands_dir(dep, None), "ada", [])
    src.close()
    assert target.resolve() in {t.resolve() for t in touched} and guides.deployed_version(target) == 1
    # restored as the install journaled it (BUG-000107): recorded, not refused as unchanged
    assert ".criterion/guides/instruction-files.md" not in journal.unjournaled(load(project))


@pytest.mark.parametrize(
    "yaml, template, refusal",
    [
        (GUIDES_YAML.replace("version: 1", "version: 2"), V1, "no template TEMPLATE-GUIDE-INSTRUCTION-FILES-v2.md"),
        (
            GUIDES_YAML.replace('["**/*.instructions.md", "**/copilot-instructions.md", "**/AGENTS.md"]', "[]"),
            V1,
            "`applies_to` names no file glob",
        ),
        (GUIDES_YAML, V1 + "{{secret}}\n", "unknown placeholder(s) {{secret}}"),
    ],
)
def test_init_refuses_a_module_whose_guides_are_wrong(tmp_path, yaml, template, refusal):
    mod = guided_module(tmp_path / "mods", yaml=yaml)
    write(mod / "guides" / "instruction-files" / "TEMPLATE-GUIDE-INSTRUCTION-FILES-v1.md", template)
    with pytest.raises(InitError, match=refusal.replace("(", r"\(").replace(")", r"\)").replace("{", r"\{")):
        init(request(tmp_path, module=mod))


def test_the_session_brief_names_the_globs_and_nothing_without_guides(tmp_path):
    req = _deploy(tmp_path)
    brief = guides.brief(load(req.project))
    assert "`catalyst guide for <path>`" in brief
    assert "- `instruction-files` (v1): `**/*.instructions.md`, `**/copilot-instructions.md`, `**/AGENTS.md`" in brief
    assert "`/write-instructions` writes one" in brief
    (req.at / "guides" / "instruction-files.md").unlink()
    assert guides.brief(load(req.project)) == ""


def test_glob_rules():
    assert guides.matches(["**/AGENTS.md"], "AGENTS.md")
    assert guides.matches(["AGENTS.md"], "a/b/AGENTS.md")  # a glob without '/' matches at any depth
    assert not guides.matches(["docs/*.md"], "docs/a/b.md")  # '*' stays in one segment
    assert guides.matches(["docs/**"], "docs/a/b.md")
    assert not guides.matches(["**/*.instructions.md"], "x.instructions.md.txt")
