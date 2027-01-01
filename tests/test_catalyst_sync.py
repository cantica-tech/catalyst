"""`catalyst sync plan|apply` (roadmap R2 W4)."""

import json
import shlex
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

import schema_check
from catalyst import sync
from catalyst.__main__ import main
from catalyst.deployment import load
from catalyst.init import init
from catalyst_fixtures import journal_entries
from test_catalyst_init import KERNEL, request

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


def _release(tmp: Path, version: str, kernel: Path = KERNEL) -> Path:
    """A kernel release tree at `version` (a copy of this checkout's kernel)."""
    out = tmp / f"kernel-{version}"
    shutil.copytree(kernel, out)
    (out / "manifest.json").write_text(json.dumps({"version": version}), encoding="utf-8")
    return out


def _deployment(tmp_path):
    req = request(tmp_path)
    init(req)
    # init commits its journal entry with everything else: nothing is left to commit (BUG-000056)
    deployed = (req.project / ".criterion" / "version.txt").read_text(encoding="utf-8").strip()
    pointer = next(req.project.glob("*.catalyst"))
    data = json.loads(pointer.read_text(encoding="utf-8"))
    data["agent"] = "claude-code"
    pointer.write_text(json.dumps(data), encoding="utf-8")
    return req.project, deployed


def test_plan_lists_the_changes_and_apply_makes_them_then_nothing_is_left(tmp_path):
    project, deployed = _deployment(tmp_path)
    base = _release(tmp_path, deployed)
    new = _release(tmp_path, "9.9.9")
    rod = new / "rules-of-development.template.md"
    rod.write_text(rod.read_text(encoding="utf-8") + "\n<!-- a change in 9.9.9 -->\n", encoding="utf-8")
    (new / "INVARIANTS.md").write_text((new / "INVARIANTS.md").read_text(encoding="utf-8") + "\n", encoding="utf-8")

    dep = load(project)
    src = sync.Sources(dep, new, None, base, None)
    p = sync.plan(dep, src, sync.commands_dir(dep, None))
    kinds = {(a.kind, a.change) for a in p.actions}
    assert ("document", "update") in kinds and ("invariants", "update") in kinds
    assert ("version", "update") in kinds
    _, touched = sync.apply(dep, src, sync.commands_dir(dep, None), "ada", [])
    src.close()
    root = project / ".criterion"
    assert (root / "version.txt").read_text(encoding="utf-8").strip() == "9.9.9"
    assert "a change in 9.9.9" in (root / "CODE-OF-CONDUCT.md").read_text(encoding="utf-8")
    assert json.loads(next(project.glob("*.catalyst")).read_text(encoding="utf-8"))["kernel_version"] == "9.9.9"
    last = journal_entries(root)[-1]
    assert last["command"] == "/sync-framework" and last["artifact"].startswith("kernel 9.9.9")

    dep = load(project)
    src = sync.Sources(dep, new, None, base, None)
    assert sync.plan(dep, src, sync.commands_dir(dep, None)).actions == []
    src.close()


def test_a_pointer_a_release_bump_already_moved_is_left_alone_and_the_sync_journals(tmp_path):
    """BUG-000069: the release bump set the pointer's kernel_version and today's date, journaled; the sync used to
    rewrite it identical, then refuse to journal it as unchanged, half-applied."""
    import datetime

    from catalyst import journal

    project, deployed = _deployment(tmp_path)
    base = _release(tmp_path, deployed)
    new = _release(tmp_path, "9.9.9")
    pointer = next(project.glob("*.catalyst"))
    data = json.loads(pointer.read_text(encoding="utf-8"))
    data.update(kernel_version="9.9.9", updated=datetime.date.today().isoformat())
    pointer.write_text(json.dumps(data), encoding="utf-8")
    dep = load(project)
    journal.append(
        dep,
        journal.AppendRequest(
            command="/release",
            action="update",
            artifact="release 9.9.9",
            targets=[],
            intent=["bump"],
            files=[str(pointer)],
            actor="ada",
            tier="chore",
        ),
    )
    before = pointer.read_bytes()

    dep = load(project)
    src = sync.Sources(dep, new, None, base, None)
    _, touched = sync.apply(dep, src, sync.commands_dir(dep, None), "ada", [])
    src.close()
    root = project / ".criterion"
    assert (root / "version.txt").read_text(encoding="utf-8").strip() == "9.9.9"
    assert pointer.read_bytes() == before and pointer not in touched
    last = journal_entries(root)[-1]
    assert last["command"] == "/sync-framework"
    assert any(f["path"].endswith("version.txt") for f in last["files"])


def test_the_agent_files_catalyst_once_wrote_into_the_project_are_retired(tmp_path):
    project, deployed = _deployment(tmp_path)
    base = _release(tmp_path, deployed)
    (base / "commands").mkdir()
    (base / "commands" / "status.md").write_text("as released\n", encoding="utf-8")
    new = _release(tmp_path, "9.9.9")
    commands = project / ".claude" / "commands"
    commands.mkdir(parents=True)
    (commands / "status.md").write_text("as released\n", encoding="utf-8")  # shipped copy
    (commands / "check-rules.md").write_text("First run `catalyst spec check-rules`.\n", encoding="utf-8")
    (commands / "user-add.md").write_text("my own procedure\n", encoding="utf-8")  # edited
    (commands / "dogfood.md").write_text("not catalyst's\n", encoding="utf-8")
    settings = project / ".claude" / "settings.json"
    settings.write_text(
        json.dumps(
            {
                "hooks": {
                    "Stop": [{"hooks": [{"type": "command", "command": '"$HOME/.catalyst/bin/catalyst" hook stop'}]}],
                    "SessionStart": [
                        {"hooks": [{"type": "command", "command": "python3 .criterion/bin/catalyst.pyz hook start"}]},
                        {"hooks": [{"type": "command", "command": "echo mine"}]},
                    ],
                },
                "permissions": {"allow": ["Bash(ls)"]},
            }
        ),
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(project), "add", ".claude"], check=True)  # tracked, as init left them
    subprocess.run(
        ["git", "-C", str(project), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "wiring"], check=True
    )
    dep = load(project)
    src = sync.Sources(dep, new, None, base, None)
    p = sync.plan(dep, src, sync.commands_dir(dep, None))
    changes = {(a.kind, a.target): a.change for a in p.actions if a.kind in ("command", "agent-hook")}
    assert changes == {
        ("command", ".claude/commands/status.md"): "remove",
        ("command", ".claude/commands/check-rules.md"): "remove",
        ("command", ".claude/commands/user-add.md"): "conflict",
        ("agent-hook", ".claude/settings.json"): "remove",
    }
    sync.apply(dep, src, sync.commands_dir(dep, None), "ada", [])
    src.close()
    assert sorted(f.name for f in commands.iterdir()) == ["dogfood.md", "user-add.md"]
    assert json.loads(settings.read_text(encoding="utf-8")) == {
        "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo mine"}]}]},
        "permissions": {"allow": ["Bash(ls)"]},
    }


def test_migrations_between_the_versions_are_listed_in_order(tmp_path):
    index = tmp_path / "migrations.md"
    index.write_text(
        "| [`0.46.0/a.md`](0.46.0/a.md) | `0.45.0` | `0.46.0` | a |\n"
        "| [`0.47.0/b.md`](0.47.0/b.md) | `0.46.1` | `0.47.0` | b |\n"
        "| [`0.48.0/c.md`](0.48.0/c.md) | `0.47.0` | `0.48.0` | c |\n",
        encoding="utf-8",
    )
    assert [m["file"] for m in sync.migrations(index, "0.46.0", "0.47.0", "kernel")] == ["0.47.0/b.md"]
    assert [m["file"] for m in sync.migrations(index, "0.45.0", "0.48.0", "kernel")] == [
        "0.46.0/a.md",
        "0.47.0/b.md",
        "0.48.0/c.md",
    ]


def test_a_module_upgrade_lists_the_migrations_of_the_module_releases_it_crosses(tmp_path):
    """BUG-000042: a module migration belongs to its module release ("Module `3.3.0`."), so moving the module from
    3.2.0 to 3.4.1 lists 3.3.0's and 3.4.0's however little the kernel moves; a row naming no release keeps the
    kernel range."""
    index = tmp_path / "migrations.md"
    index.write_text(
        "| [`0.40.0/old.md`](0.40.0/old.md) | `0.39.0` | `0.40.0` | Module `2.2.0`. Old. |\n"
        "| [`0.83.0/adr.md`](0.83.0/adr.md) | `0.82.0` | `0.83.0` | Module `3.3.0`. Decisions. |\n"
        "| [`0.87.0/dates.md`](0.87.0/dates.md) | `0.86.0` | `0.87.0` | Module `3.4.0`. Dates. |\n"
        "| [`0.117.1/plain.md`](0.117.1/plain.md) | `0.117.0` | `0.117.1` | No release named. |\n",
        encoding="utf-8",
    )
    files = [m["file"] for m in sync.module_migrations(index, "0.117.0", "0.117.1", "3.2.0", "3.4.1")]
    assert files == ["0.83.0/adr.md", "0.87.0/dates.md", "0.117.1/plain.md"]
    assert [m["file"] for m in sync.module_migrations(index, "0.117.0", "0.117.1", "3.4.1", "3.4.1")] == [
        "0.117.1/plain.md"
    ]
    assert sync.module_migrations(index, "0.117.0", "0.117.1", None, "3.4.1") == [
        m for m in sync.module_migrations(index, "0.117.0", "0.117.1", None, "3.4.1") if m["file"] == "0.117.1/plain.md"
    ]


def test_the_cli_plans_without_writing(tmp_path, capsys):
    project, deployed = _deployment(tmp_path)
    base = _release(tmp_path, deployed)
    new = _release(tmp_path, "9.9.9")
    before = (project / ".criterion" / "version.txt").read_text(encoding="utf-8")
    assert main(["--project", str(project), "sync", "plan", "--kernel", str(new), "--base-kernel", str(base)]) == 0
    assert "Plan: kernel" in capsys.readouterr().out
    args = ["--project", str(project), "sync", "plan", "--kernel", str(new), "--base-kernel", str(base), "--json"]
    assert main(args) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["to_kernel"] == "9.9.9" and schema_check.problems(plan, schema_check.load("sync-plan")) == []
    assert (project / ".criterion" / "version.txt").read_text(encoding="utf-8") == before
    assert main(["--project", str(project), "sync", "plan", "--kernel", str(tmp_path / "nope")]) == 1


def test_verbatim_kernel_documents_follow_the_release_unless_edited(tmp_path):
    project, deployed = _deployment(tmp_path)
    base = _release(tmp_path, deployed)
    new = _release(tmp_path, "9.9.9")
    (new / "ANALYSIS-PLAYBOOK.md").write_text("playbook 9.9.9\n", encoding="utf-8")
    (new / "definitions" / "README.md").write_text("readme 9.9.9\n", encoding="utf-8")
    (project / ".criterion" / "definitions" / "README.md").write_text("my notes\n", encoding="utf-8")
    dep = load(project)
    src = sync.Sources(dep, new, None, base, None)
    p = sync.plan(dep, src, None)
    changes = {a.target: a.change for a in p.actions if a.kind == "kernel-doc"}
    assert changes == {".criterion/ANALYSIS-PLAYBOOK.md": "update", ".criterion/definitions/README.md": "conflict"}
    sync.apply(dep, src, None, "ada", [])
    src.close()
    root = project / ".criterion"
    assert (root / "ANALYSIS-PLAYBOOK.md").read_text(encoding="utf-8") == "playbook 9.9.9\n"
    assert (root / "definitions" / "README.md").read_text(encoding="utf-8") == "my notes\n"


def test_apply_brings_the_criterions_runtime_to_the_vendored_cli(tmp_path, monkeypatch):
    """BUG-000010: the launcher and the hooks run the criterion's `.venv`."""
    from catalyst import runtime as rt

    project, _ = _deployment(tmp_path)
    root = project / ".criterion"
    (root / "bin").mkdir(exist_ok=True)
    (root / "bin" / "catalyst.pyz").write_bytes(b"pyz")
    assert sync.refresh_runtime(load(project)) is None  # no runtime of its own: nothing to refresh
    (root / ".venv").mkdir()
    (root / ".venv" / rt.MARKER).write_text("0.1.0\n", encoding="utf-8")
    asked = []
    monkeypatch.setattr(rt, "pyz_version", lambda pyz: "9.9.9")
    monkeypatch.setattr(rt, "install_into", lambda c, v, pyz: (asked.append((c, v)), (c / ".venv", True))[1])
    assert sync.refresh_runtime(load(project)) == "9.9.9"
    assert asked == [(root, "9.9.9")]
    monkeypatch.setattr(rt, "install_into", lambda c, v, pyz: (c / ".venv", False))
    assert sync.refresh_runtime(load(project)) is None  # already there


def _new_cli(tmp_path, project, gate: bool):
    """A deployment vendoring an old CLI (with its gate hash when `gate`), and a release shipping another."""
    import hashlib

    from catalyst.criterion import GATE_HASH

    root = project / ".criterion"
    (root / "bin").mkdir(exist_ok=True)
    (root / "bin" / "catalyst.pyz").write_bytes(b"the old cli")
    if gate:
        old = hashlib.sha256(b"the old cli").hexdigest()
        (root / GATE_HASH).write_text(f"{old}  bin/catalyst.pyz\n", encoding="utf-8")
    new = _release(tmp_path, "9.9.9")
    (new / "bin").mkdir(exist_ok=True)
    (new / "bin" / "catalyst.pyz").write_bytes(b"the new cli")
    return root, new


def test_a_sync_that_replaces_the_cli_rewrites_the_gate_hash_and_journals_it(tmp_path):
    """BUG-000071: only `criterion push` rewrote the hash, so a sync published by a plain push failed the CI gate."""
    project, deployed = _deployment(tmp_path)
    root, new = _new_cli(tmp_path, project, gate=True)
    dep = load(project)
    src = sync.Sources(dep, new, None, _release(tmp_path, deployed), None)
    _, touched = sync.apply(dep, src, None, "ada", [])
    src.close()
    assert (root / "bin" / "catalyst.pyz").read_bytes() == b"the new cli"
    # what the criterion's CI gate runs (`sha256sum`; macOS has `shasum`)
    tool = ["sha256sum"] if shutil.which("sha256sum") else ["shasum", "-a", "256"]
    checked = subprocess.run(
        [*tool, "--check", "--strict", "bin/catalyst.pyz.sha256"], cwd=root, capture_output=True, check=False
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr
    assert root / "bin" / "catalyst.pyz.sha256" in touched
    journaled = {f["path"] for f in journal_entries(root)[-1]["files"]}
    assert ".criterion/bin/catalyst.pyz.sha256" in journaled and ".criterion/bin/catalyst.pyz" in journaled


def test_a_criterion_without_the_gate_gets_no_gate_hash_from_a_sync(tmp_path):
    project, deployed = _deployment(tmp_path)
    root, new = _new_cli(tmp_path, project, gate=False)
    dep = load(project)
    src = sync.Sources(dep, new, None, _release(tmp_path, deployed), None)
    _, touched = sync.apply(dep, src, None, "ada", [])
    src.close()
    assert (root / "bin" / "catalyst.pyz").read_bytes() == b"the new cli"
    assert not (root / "bin" / "catalyst.pyz.sha256").exists()
    assert root / "bin" / "catalyst.pyz.sha256" not in touched


def test_a_dropped_kernel_type_leaves_a_deployment_that_holds_none_of_it(tmp_path):
    project, deployed = _deployment(tmp_path)
    root = project / ".criterion"
    for rel in ("development/meta-tags/meta-tags.md", "development/meta-tags/templates/TEMPLATE-META-TAG-v1.md"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("# a seeded file\n", encoding="utf-8")
    (root / "definitions" / "meta-tag.md").write_text("# Meta-tag\n", encoding="utf-8")
    git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "an older kernel's meta-tags"], check=True)
    base, new = _release(tmp_path, deployed), _release(tmp_path, "9.9.9")
    dep = load(project)
    src = sync.Sources(dep, new, None, base, None)
    assert ("retired-type", "remove") in {(a.kind, a.change) for a in sync.plan(dep, src, None).actions}
    _, touched = sync.apply(dep, src, None, "ada", [])
    src.close()
    assert not (root / "development" / "meta-tags").exists() and not (root / "definitions" / "meta-tag.md").exists()
    assert root / "definitions" / "meta-tag.md" in touched  # journaled with the sync

    (root / "development" / "meta-tags").mkdir(parents=True)
    (root / "development" / "meta-tags" / "tag-owner-REQ-000001.md").write_text("# a tag\n", encoding="utf-8")
    dep = load(project)
    src = sync.Sources(dep, new, None, new, None)
    actions = [(a.kind, a.change) for a in sync.plan(dep, src, None).actions]
    src.close()
    assert ("retired-type", "skip") in actions and ("retired-type", "remove") not in actions


def test_a_dropped_type_stays_while_the_shared_gate_runs_an_older_kernel(tmp_path, monkeypatch):
    project, deployed = _deployment(tmp_path)
    root = project / ".criterion"
    (root / "definitions" / "meta-tag.md").write_text("# Meta-tag\n", encoding="utf-8")
    monkeypatch.setattr(sync, "gate_version", lambda dep: "0.68.1")
    actions = [(a.kind, a.change, a.detail) for a in sync._retired_types(load(project))]
    assert actions[0][:2] == ("retired-type", "skip") and "once the shared criterion runs 0.69.0" in actions[0][2]
    monkeypatch.setattr(sync, "gate_version", lambda dep: "0.69.0")
    assert [(a.kind, a.change) for a in sync._retired_types(load(project))] == [("retired-type", "remove")]


def test_a_type_the_module_adds_gets_its_folder_and_can_be_created(tmp_path):
    """A sync that brings a new type scaffolds its folder, templates and index
    as `init` does, so `catalyst new` works at once (REQ-000057)."""
    project, deployed = _deployment(tmp_path)
    base = _release(tmp_path, deployed)
    mod = tmp_path / "example-process-0.3.0"
    shutil.copytree(tmp_path / "example-process", mod)
    yaml = (mod / "module.yaml").read_text(encoding="utf-8")
    yaml = yaml.replace("version: 0.2.0", "version: 0.3.0").replace(
        "  - id: SUB\n    schema: schemas/sub.yaml\n",
        "  - id: SUB\n    schema: schemas/sub.yaml\n  - id: NOTE\n    schema: schemas/note.yaml\n",
    )
    yaml += "  - entity_type: NOTE\n    template_path: templates/note.template.md\n"
    (mod / "module.yaml").write_text(yaml, encoding="utf-8")
    (mod / "version.txt").write_text("0.3.0\n", encoding="utf-8")
    (mod / "schemas" / "note.yaml").write_text(
        "id_prefix: NOTE\nname: Note\nplural_name: Notes\nfolder: notes\ngrounding: none\n\nfields:\n"
        "  - name: ID\n    kind: text\n    required: true\n  - name: Status\n    kind: enum\n    required: true\n"
        "    allowed_values:\n      - Open\n      - Done\n",
        encoding="utf-8",
    )
    (mod / "templates" / "note.template.md").write_text(
        "# `NOTE-NNNNNN` — {{title}}\n\n| Field | Value |\n|---|---|\n| **ID** | `NOTE-NNNNNN` |\n"
        "| **Status** | Open |\n\n## Text\n\nText.\n",
        encoding="utf-8",
    )
    dep = load(project)
    src = sync.Sources(dep, KERNEL, mod, base, None)
    p = sync.plan(dep, src, sync.commands_dir(dep, None))
    assert ("type-folder", ".criterion/notes", "add") in {(a.kind, a.target, a.change) for a in p.actions}
    _, touched = sync.apply(dep, src, sync.commands_dir(dep, None), "ada", [])
    src.close()
    root = project / ".criterion"
    assert (root / "notes" / "templates" / "TEMPLATE-NOTE-v1.md").is_file()
    assert (root / "notes" / "notes.md").is_file()
    assert root / "notes" / "notes.md" in touched
    assert main(["--project", str(project), "new", "NOTE", "--title", "First note", "--as", "ada"]) == 0
    assert list((root / "notes").glob("NOTE-000001-*.md"))


def test_the_cli_is_built_from_a_checkout_when_packaging_is_not_importable(tmp_path, monkeypatch):
    """Run from a deployment's single-file CLI, `package_release` is not importable: the checkout builds its own CLI
    in a subprocess (BUG-000036: `catalyst module upgrade … --kernel <checkout>` crashed)."""
    from types import SimpleNamespace

    from catalyst.sync import Sources

    monkeypatch.setitem(sys.modules, "package_release", None)  # `import package_release` raises ImportError
    built = Sources._find_cli(SimpleNamespace(kernel=KERNEL, tmp=tmp_path))  # type: ignore[arg-type]
    assert built == tmp_path / "catalyst.pyz" and zipfile.is_zipfile(built)


def test_the_four_eyes_verification_is_waived_only_for_the_cli_and_the_version(tmp_path, capsys, monkeypatch):
    """BUG-000114: the plan, the apply and the journal entry say the same."""
    plan = sync.Plan(
        "1.0.0", "1.0.1", "2.0.0", None, [sync.Action("cli", "x", "update"), sync.Action("version", "y", "update")]
    )
    assert plan.verification == "waived" and "not needed" in sync.render(plan)
    plan.migrations = [{"owner": "kernel", "file": "m.md", "from": "1.0.0", "to": "1.0.1"}]
    assert plan.verification == "required"
    plan.migrations, plan.actions = [], [*plan.actions, sync.Action("document", "z", "skip")]
    assert plan.verification == "required"

    project, deployed = _deployment(tmp_path)
    base, light, full = _release(tmp_path, deployed), _release(tmp_path, "9.9.8"), _release(tmp_path, "9.9.9")
    assert main(["--project", str(project), "sync", "apply", "--kernel", str(light), "--base-kernel", str(base)]) == 0
    assert "Four-eyes verification: not needed" in capsys.readouterr().out
    assert journal_entries(project / ".criterion")[-1]["verification"] == "waived"

    invariants = full / "INVARIANTS.md"
    invariants.write_text(invariants.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    assert main(["--project", str(project), "sync", "apply", "--kernel", str(full), "--base-kernel", str(light)]) == 0
    out = capsys.readouterr().out
    assert "Four-eyes verification: needed" in out and f'--artifact "{sync.approval("9.9.9")}"' in out
    assert journal_entries(project / ".criterion")[-1]["verification"] == "required"
    dep = load(project)
    assert "not recorded as approved" in (sync.unfinished(dep, "9.9.9", deployed) or "")

    # the command it prints, run as printed, is what records the approval
    said = next(line for line in out.splitlines() if "catalyst journal append" in line).split("catalyst ", 1)[1]
    monkeypatch.chdir(project)  # where the agent runs it
    (project / ".criterion" / "DEPLOYMENT.md").write_text("# Deployment\n", encoding="utf-8")
    assert main(shlex.split(said)) == 0, capsys.readouterr().err
    assert sync.unfinished(dep, "9.9.9", deployed) is None


# --- a deployment with no module (BUG-000117) -----------------------------------
def _bare(tmp_path) -> tuple[Path, Path, Path, str]:
    """A deployment with no module, its criterion, the kernel it was installed from, and that kernel's version."""
    req = request(tmp_path, module_id=None, module=None)
    init(req)
    root = req.project / ".criterion"
    deployed = (root / "version.txt").read_text(encoding="utf-8").strip()
    return req.project, root, _release(tmp_path, deployed), deployed


def _changed(tmp_path, version: str, *lines: str) -> Path:
    """A kernel release at `version` whose development rules end with `lines`."""
    out = _release(tmp_path, version)
    rod = out / "rules-of-development.template.md"
    rod.write_text(rod.read_text(encoding="utf-8") + "".join(f"\n<!-- {x} -->\n" for x in lines), encoding="utf-8")
    return out


def _apply(project: Path, new: Path, base: Path) -> int:
    return main(["--project", str(project), "sync", "apply", "--kernel", str(new), "--base-kernel", str(base)])


def _composed_with(root: Path) -> str | None:
    return json.loads((root / "composition.json").read_text(encoding="utf-8")).get("kernel")


def test_a_sync_with_no_module_brings_the_governing_documents_up_and_keeps_local_edits(tmp_path, capsys):
    project, root, base, deployed = _bare(tmp_path)
    assert _composed_with(root) == deployed
    conduct = root / "CODE-OF-CONDUCT.md"
    title, rest = conduct.read_text(encoding="utf-8").split("\n", 1)
    conduct.write_text(f"{title} (ours)\n{rest}", encoding="utf-8")
    assert _apply(project, _changed(tmp_path, "9.9.8", "new in 9.9.8"), base) == 0
    assert "Four-eyes verification: needed" in capsys.readouterr().out
    text = conduct.read_text(encoding="utf-8")
    assert "new in 9.9.8" in text and text.startswith(f"{title} (ours)\n")
    assert _composed_with(root) == "9.9.8"
    assert ".criterion/composition.json" in [f["path"] for f in journal_entries(root)[-1]["files"]]
    assert main(["--project", str(project), "check"]) in (0, 1)
    assert "composition.json" not in capsys.readouterr().out  # what the sync wrote, it journaled

    (tmp_path / "again").mkdir()
    same = _changed(tmp_path / "again", "9.9.9", "new in 9.9.8")
    dep = load(project)
    src = sync.Sources(dep, same, None, tmp_path / "kernel-9.9.8", None)
    p = sync.plan(dep, src, None)
    src.close()
    assert "document" not in {a.kind for a in p.actions} and p.verification == "waived"


def _left_behind(tmp_path) -> tuple[Path, Path, Path, Path]:
    """A project whose documents an older catalyst left at the version installed while it synced to 9.9.8."""
    project, root, base, _ = _bare(tmp_path)
    old = {f: (root / f).read_text(encoding="utf-8") for f in ("CODE-OF-CONDUCT.md", "composition.json")}
    behind = _changed(tmp_path, "9.9.8", "new in 9.9.8")
    assert _apply(project, behind, base) == 0
    (root / "CODE-OF-CONDUCT.md").write_text(old["CODE-OF-CONDUCT.md"], encoding="utf-8")
    params = json.loads(old["composition.json"])
    del params["kernel"]  # it recorded none
    (root / "composition.json").write_text(json.dumps(params, indent=2), encoding="utf-8")
    return project, root, base, behind


def test_the_next_sync_repairs_a_project_left_behind_even_at_its_own_version(tmp_path, capsys):
    project, root, base, behind = _left_behind(tmp_path)
    dep = load(project)
    assert sync.composed(dep) == base.name.removeprefix("kernel-")  # from the journal: what it was installed at
    assert _apply(project, behind, base) == 0
    assert "new in 9.9.8" in (root / "CODE-OF-CONDUCT.md").read_text(encoding="utf-8")
    assert _composed_with(root) == "9.9.8" and sync.composed(dep) == "9.9.8"


def test_a_project_left_behind_gets_every_change_since_not_only_the_last(tmp_path, capsys):
    project, root, base, _ = _left_behind(tmp_path)
    assert _apply(project, _changed(tmp_path, "9.9.9", "new in 9.9.8", "new in 9.9.9"), base) == 0
    text = (root / "CODE-OF-CONDUCT.md").read_text(encoding="utf-8")
    assert "new in 9.9.8" in text and "new in 9.9.9" in text and "<<<<<<<" not in text


def test_a_base_that_is_not_the_documents_own_is_not_merged_from_and_stays_recorded(tmp_path, capsys):
    """Given the deployed version's kernel for documents that are older: said as a skip, and not forgotten."""
    project, root, base, behind = _left_behind(tmp_path)
    assert _apply(project, _changed(tmp_path, "9.9.9", "new in 9.9.8", "new in 9.9.9"), behind) == 0
    installed = base.name.removeprefix("kernel-")
    out = capsys.readouterr().out
    assert f"no base kernel {installed} found" in out and "Four-eyes verification: needed" in out
    assert _composed_with(root) == installed
    assert _apply(project, tmp_path / "kernel-9.9.9", base) == 0  # with the right one, the same version repairs it
    assert "new in 9.9.9" in (root / "CODE-OF-CONDUCT.md").read_text(encoding="utf-8")


def test_recompose_needs_a_base_module_only_when_there_is_a_module(tmp_path, capsys):
    project, root, base, _ = _bare(tmp_path)
    new = _changed(tmp_path, "9.9.8", "new in 9.9.8")
    argv = ["recompose", "--base-kernel", str(base), "--kernel", str(new)]
    assert main(["--project", str(project), *argv]) == 0
    assert "new in 9.9.8" in (root / "CODE-OF-CONDUCT.md").read_text(encoding="utf-8")
    (tmp_path / "with").mkdir()
    other, _ = _deployment(tmp_path / "with")
    capsys.readouterr()
    assert main(["--project", str(other), *argv]) == 2 and "--base-module" in capsys.readouterr().err
