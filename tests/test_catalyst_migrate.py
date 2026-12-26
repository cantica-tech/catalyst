"""`catalyst migrate` (roadmap R3.4, design G-43): what a deployment is behind
on, and the mechanical part of catching up."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

import project_file
import schema_check
from catalyst import journal, migrate
from catalyst.__main__ import main
from catalyst.deployment import load
from catalyst_fixtures import journal_entries
from test_catalyst_init import KERNEL
from test_catalyst_sync import _deployment

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


def _kernel(tmp: Path, rule_line: str | None = None) -> Path:
    """A copy of this checkout's kernel; with `rule_line`, its rule template gains that line."""
    out = tmp / "kernel"
    shutil.copytree(KERNEL, out)
    if rule_line:
        t = out / "templates" / "rule.template.md"
        t.write_text(t.read_text(encoding="utf-8") + f"\n{rule_line}\n", encoding="utf-8")
    return out


def _home(tmp_path):
    """A deployment moved to the home store, its layout current."""
    project, _ = _deployment(tmp_path)
    migrate.apply(project, None, "ada", ["to the home store first"], runtime=False)
    return project


def test_a_legacy_layout_is_planned_then_moved_to_the_home_store(tmp_path):
    project, _ = _deployment(tmp_path)
    p = migrate.plan(project, None)
    assert [s.kind for s in p.steps] == ["layout"] and p.steps[0].auto
    before, done = migrate.apply(project, None, "ada", ["the legacy layout, moved"], runtime=False)
    assert before.steps[0].taken and done
    assert (project / "catalyst.toml").is_file() and not list(project.glob("*.catalyst"))
    assert project_file.resolve(project) == project_file.home_criterion("app")
    assert migrate.plan(project, None).steps == []


def test_a_kernel_template_the_deployment_lacks_is_added_as_its_next_version_once(tmp_path):
    project = _home(tmp_path)
    kernel = _kernel(tmp_path, "A line the next kernel adds.")
    p = migrate.plan(project, kernel)
    (step,) = [s for s in p.steps if s.kind == "template"]
    assert step.auto and step.target == "rules/templates/TEMPLATE-RULE-v2.md"
    migrate.apply(project, kernel, "ada", ["the rule template's new line"])
    root = load(project).root
    added = root / "rules" / "templates" / "TEMPLATE-RULE-v2.md"
    assert "A line the next kernel adds." in added.read_text(encoding="utf-8")
    assert "Copy this file" not in added.read_text(encoding="utf-8")  # seeded as init seeds, never raw
    assert "| v2 | `TEMPLATE-RULE-v2.md` |" in (root / "rules" / "templates" / "templates-rule.md").read_text(
        encoding="utf-8"
    )
    entry = journal_entries(root)[-1]
    assert (entry["command"], entry["action"], entry["tier"]) == ("catalyst migrate", "update", "chore")
    assert {f["path"].rsplit("/", 1)[-1] for f in entry["files"]} == {"TEMPLATE-RULE-v2.md", "templates-rule.md"}
    assert [s for s in migrate.plan(project, kernel).steps if s.kind == "template"] == []  # held now


def test_a_template_copied_raw_counts_as_held_and_a_later_own_version_stays_latest(tmp_path):
    project = _home(tmp_path)
    kernel = _kernel(tmp_path, "A line the next kernel adds.")
    folder = load(project).root / "rules" / "templates"
    shutil.copyfile(kernel / "templates" / "rule.template.md", folder / "TEMPLATE-RULE-v2.md")  # raw, by hand
    (folder / "TEMPLATE-RULE-v3.md").write_text("# The team's own rule template\n", encoding="utf-8")
    assert [s for s in migrate.plan(project, kernel).steps if s.kind == "template"] == []


def test_a_module_template_is_offered_and_added_only_when_asked(tmp_path):
    project = _home(tmp_path)
    root = load(project).root
    tree = root / "modules" / "example-process"
    template = next(p for p in sorted(tree.rglob("*.template.md")) if "templates" in p.parts)
    template.write_text(template.read_text(encoding="utf-8") + "\nA row the module adds.\n", encoding="utf-8")
    offered = [s for s in migrate.plan(project, None).steps if s.kind == "template"]
    assert offered and all(not s.auto and s.type for s in offered)
    step = offered[0]
    migrate.apply(project, None, "ada", ["nothing optional taken"])
    assert not (root / step.target).exists()
    before, done = migrate.apply(project, None, "ada", ["the module's new row, asked for"], templates={step.type})
    assert (root / step.target).is_file() and [s.taken for s in before.steps if s.target == step.target] == [True]
    assert done == [f"added {step.detail[4:].split(' (optional')[0]}"]


def test_a_declined_module_template_is_no_longer_offered_until_the_module_ships_another(tmp_path):
    project = _home(tmp_path)
    root = load(project).root
    tree = root / "modules" / "example-process"
    template = next(p for p in sorted(tree.rglob("*.template.md")) if "templates" in p.parts)
    template.write_text(template.read_text(encoding="utf-8") + "\nA row the module adds.\n", encoding="utf-8")
    (step, *_) = [s for s in migrate.plan(project, None).steps if s.kind == "template"]
    done = migrate.decline(project, None, "ada", ["the team keeps its own"], {step.type})
    assert done == [f"declined {step.target}"]
    assert step.target not in [s.target for s in migrate.plan(project, None).steps]
    (row,) = [d for d in json.loads((root / migrate.DECLINED).read_text())["templates"] if d["type"] == step.type]
    assert (row["file"], row["by"]) == (step.target, "ada") and len(row["sha256"]) == 64
    entry = journal_entries(root)[-1]
    assert entry["command"] == "catalyst migrate --decline"
    assert [f["path"].rsplit("/", 1)[-1] for f in entry["files"]] == ["declined.json"]
    migrate.apply(project, None, "ada", ["all that is offered"], templates={"all"})
    assert not (root / step.target).exists()  # `all` takes no declined template
    template.write_text(template.read_text(encoding="utf-8") + "Another row.\n", encoding="utf-8")
    assert step.target in [s.target for s in migrate.plan(project, None).steps]  # a different one: offered again


def test_naming_a_declined_template_adds_it_and_clears_the_decline(tmp_path):
    project = _home(tmp_path)
    root = load(project).root
    tree = root / "modules" / "example-process"
    template = next(p for p in sorted(tree.rglob("*.template.md")) if "templates" in p.parts)
    template.write_text(template.read_text(encoding="utf-8") + "\nA row the module adds.\n", encoding="utf-8")
    (step, *_) = [s for s in migrate.plan(project, None).steps if s.kind == "template"]
    migrate.decline(project, None, "ada", ["not now"], {step.type})
    migrate.apply(project, None, "ada", ["wanted after all"], templates={step.type})
    assert (root / step.target).is_file()
    assert step.type not in [d["type"] for d in json.loads((root / migrate.DECLINED).read_text())["templates"]]


def test_declining_nothing_offered_is_refused(tmp_path):
    project = _home(tmp_path)
    with pytest.raises(migrate.MigrateError, match="no optional template step"):
        migrate.decline(project, None, "ada", [], {"NOPE"})


def test_the_judgment_steps_since_a_version_are_listed_with_their_qualifiers_never_taken(tmp_path):
    project = _home(tmp_path)
    p = migrate.plan(project, KERNEL, since="0.92.0")
    judged = [s for s in p.steps if s.kind == "judgment"]
    assert judged and all(not s.auto and s.source for s in judged)
    roles = [s for s in judged if s.source == "kernel: migrations/0.93.0/roles-grant-commands.md"]
    assert any(s.detail.startswith("for each role") for s in roles)
    assert any(s.detail.startswith("(only if the owner asks)") for s in roles)
    assert not any("as its next version" in s.detail for s in judged)  # a template step is catalyst's
    later = migrate.plan(project, KERNEL, since="0.93.0").steps
    assert not [s for s in later if s.target == "kernel 0.93.0"]  # a migration at or before `since` is not listed


def test_a_judgment_step_catalyst_can_check_drops_once_taken_and_the_others_stay_marked(tmp_path, capsys):
    """BUG-000075: every judgment step stayed listed after it was taken. One whose outcome is on disk (a
    definition's version, `IAM/landing.json`, no mention of the criterion's old place left) drops once done."""
    project = _home(tmp_path)
    root = load(project).root

    def judged():
        return [s for s in migrate.plan(project, KERNEL, since="0.105.0").steps if s.kind == "judgment"]

    def about(steps, text):
        return [s for s in steps if text in s.detail]

    steps = judged()
    # the fixture's user, role and ledger definitions are at v2 and nothing names `.criterion`: taken
    assert not about(steps, "catalyst definition migrate user 2")
    assert not about(steps, "catalyst definition migrate ledger 2")
    assert not about(steps, "the criterion's old place")
    (landing,) = about(steps, "choose the landing policy")
    assert landing.checkable
    (restart,) = about(steps, "restart the server")
    assert not restart.checkable  # nothing on disk says it was done: it stays, marked
    # undone again, each comes back
    ledger = root / "definitions" / "ledger.md"
    ledger.write_text(ledger.read_text(encoding="utf-8").replace("**Version** | 2", "**Version** | 1"), "utf-8")
    (root / "NOTES.md").write_text(
        "See `.criterion/rules/rules.md`.\n\nThe criterion was kept in .criterion.\n", "utf-8"
    )
    steps = judged()
    assert [s.checkable for s in about(steps, "catalyst definition migrate ledger 2")] == [True]
    assert [s.checkable for s in about(steps, "the criterion's old place\"")] == [True]
    mentions = [s for s in steps if s.source == migrate.OLD_PLACE]  # NOTES.md's bare mention
    assert mentions and all(s.checkable for s in mentions)
    # the landing policy chosen: its step drops
    (root / "IAM" / "landing.json").write_text('{"policy": "standard"}\n', encoding="utf-8")
    assert not about(judged(), "choose the landing policy")
    capsys.readouterr()
    assert main(["--project", str(project), "migrate", "--kernel", str(KERNEL), "--since", "0.105.0"]) == 0
    out = capsys.readouterr().out
    assert "restart the server" in out and "not checkable" in out.split("restart the server")[1].splitlines()[0]


def test_the_cli_prints_what_its_schema_describes_and_applies(tmp_path, capsys):
    project = _home(tmp_path)
    kernel = _kernel(tmp_path, "A line the next kernel adds.")
    capsys.readouterr()
    args = ["--project", str(project), "migrate", "--kernel", str(kernel)]
    assert main([*args, "--json"]) == 0
    planned = json.loads(capsys.readouterr().out)
    assert schema_check.problems(planned, schema_check.load("migrate")) == []
    assert planned["applied"] is False and any(s["kind"] == "template" for s in planned["steps"])
    assert main([*args, "--apply", "--as", "ada", "--json"]) == 0
    applied = json.loads(capsys.readouterr().out)
    assert schema_check.problems(applied, schema_check.load("migrate")) == []
    assert applied["applied"] and applied["done"]
    assert main(args) == 0
    assert "nothing to migrate" in capsys.readouterr().out


def test_outside_a_project_it_says_so(tmp_path, capsys):
    (tmp_path / "empty").mkdir()
    subprocess.run(["git", "init", "-q", str(tmp_path / "empty")], check=True)
    assert main(["--project", str(tmp_path / "empty"), "migrate"]) == 4  # no deployment (REQ-000110)
    assert "no catalyst.toml" in capsys.readouterr().err


def test_a_migration_starting_before_the_previous_kernel_still_lists_its_judgment_steps(tmp_path):
    """0.104.0's migration starts at 0.103.0; a deployment synced from 0.103.1 still owes its steps (BUG-000028)."""
    project = _home(tmp_path)
    p = migrate.plan(project, KERNEL, since="0.103.1")
    sources = {s.source for s in p.steps if s.kind == "judgment"}
    assert "kernel: migrations/0.104.0/workflow-governance.md" in sources


# --- migration 0.106.0: people out of the criterion (design 29) -----------------------------
def _roles_template(root: Path) -> list[dict]:
    folder = root / "IAM" / "roles" / "templates"
    _, latest = migrate._latest_roles_template(folder)
    assert latest is not None
    return json.loads(latest.read_text(encoding="utf-8"))["roles"]


def _registry(project: Path, roles: list[dict]) -> Path:
    """The deployment's roles registry, journaled as a real one is, before the migration retires it; its roles
    templates as a deployment made before 0.109.0 holds them (without the kernel's Criterion Admin)."""
    from catalyst import journal

    dep = load(project)
    path = dep.root / "IAM" / "roles" / "roles.json"
    path.write_text(json.dumps({"roles": roles}), encoding="utf-8")
    older = []
    for held in (dep.root / "IAM" / "roles" / "templates").glob("TEMPLATE-ROLES-v*.json"):
        doc = json.loads(held.read_text(encoding="utf-8"))
        doc["roles"] = [r for r in doc["roles"] if r.get("id") not in migrate.ADDED_KERNEL_ROLES]
        held.write_text(json.dumps(doc), encoding="utf-8")
        older.append(str(held))
    journal.append(
        dep,
        journal.AppendRequest(
            command="/role",
            action="update",
            artifact="roles",
            targets=[],
            intent=["the roles"],
            files=[str(path), *older],
            actor="ada",
            tier="chore",
        ),
    )
    return dep.root


def _all_versions(root: Path) -> dict[str, str]:
    """Every role name any version of the roles template has held, with its id."""
    out: dict[str, str] = {}
    for f in (root / "IAM" / "roles" / "templates").glob("TEMPLATE-ROLES-v*.json"):
        out.update({r["name"]: r["id"] for r in json.loads(f.read_text(encoding="utf-8"))["roles"]})
    return out


KERNEL_IDS = ["contributor", "rule-steward", "release-manager", "observer", "catalyst-admin", "criterion-admin"]


def test_the_roles_the_kernel_held_before_0_130_0_are_frozen_with_its_migration():
    """REQ-000134: the kernel's template as 0.129.0 shipped it is kept with migration 0.130.0, to recognise the roles
    a module now owns in an older criterion; the kernel's own are not among them."""
    from catalyst import roles

    former = roles.former_kernel_ids(KERNEL)
    assert former and not former & {r["id"] for r in roles.kernel_roles(KERNEL)}
    assert {"Admin", "Criterion Admin"} <= set(roles.former_kernel_names(KERNEL))


def test_the_identity_step_keeps_the_kernel_roles_under_the_kernel_ids(tmp_path):
    """BUG-000031: a kept role is shown under the provider role of the same id, so a kernel role keeps the kernel's
    id (as `catalyst-users roles provision` names it), and another role its own or its name's slug."""
    project = _home(tmp_path)
    roles = [
        {"name": "Admin", "actions": ["*"], "reconciliation": "full"},
        {"name": "Tech Lead / Architect", "actions": [], "reconciliation": "full"},
        {"name": "Knowledge Curator", "actions": ["/kb-build"], "reconciliation": "propose"},
        {"name": "Auditor", "provider_role": "auditors", "actions": []},
    ]
    root = _registry(project, roles)
    migrate.apply(project, None, "ada", ["people out of the criterion"], runtime=False)
    ids = _all_versions(root)
    assert {k: ids[k] for k in ("Admin", "Tech Lead / Architect", "Knowledge Curator", "Auditor")} == {
        "Admin": "catalyst-admin",
        "Tech Lead / Architect": "tech-lead",
        "Knowledge Curator": "knowledge-curator",
        "Auditor": "auditors",
    }
    assert ids["Criterion Admin"] == "criterion-admin"  # the kernel's role added since (migration 0.109.0)
    # migration 0.130.0: the kernel's roles, then the criterion's own; a role the kernel used to hold that no
    # installed module declares is gone
    assert [r["id"] for r in _roles_template(root)] == [*KERNEL_IDS, "knowledge-curator", "auditors"]
    assert (root / "IAM" / "roles" / "roles.retired.json").is_file()
    assert not [s for s in migrate.plan(project, None).steps if s.kind == "identity"]


def test_a_roles_template_0_106_0_slugged_is_corrected_once(tmp_path):
    project = _home(tmp_path)
    root = _registry(project, [{"name": "Admin", "actions": ["*"]}])
    migrate.apply(project, None, "ada", ["people out of the criterion"], runtime=False)
    folder = root / "IAM" / "roles" / "templates"
    n, _ = migrate._latest_roles_template(folder)
    slugged = [{"name": "Admin", "id": "admin", "actions": ["*"]}, {"name": "Curator", "id": "curator"}]
    (folder / f"TEMPLATE-ROLES-v{n + 1}.json").write_text(json.dumps({"roles": slugged}), encoding="utf-8")
    step = [s for s in migrate.plan(project, None).steps if s.kind == "identity"]
    assert step and "kernel's ids" in step[0].detail
    migrate.apply(project, None, "ada", ["the kernel roles under the kernel's ids"], runtime=False)
    held = {r["name"]: r["id"] for r in _roles_template(root)}
    assert held["Admin"] == "catalyst-admin" and held["Curator"] == "curator" and "admin" not in held.values()
    assert not [s for s in migrate.plan(project, None).steps if s.kind == "identity"]


def test_the_criterion_admin_role_is_added_once_to_a_roles_template_without_it(tmp_path):
    """Migration 0.109.0 (REQ-000091): a deployment's roles template gains the kernel's Criterion Admin as its next
    version; once any version held it, dropping it later is the team's choice and it is not added again."""
    project = _home(tmp_path)
    root = _registry(project, [{"name": "Admin", "actions": ["*"]}])
    folder = root / "IAM" / "roles" / "templates"
    migrate.apply(project, None, "ada", ["people out of the criterion"], runtime=False)
    added = [r for r in _roles_template(root) if r["id"] == "criterion-admin"]
    assert [{k: v for k, v in r.items() if k != "owner"} for r in added] == [
        migrate.ADDED_KERNEL_ROLES["criterion-admin"]
    ]
    assert "Criterion Admin role (migration 0.109.0)" in (folder / "templates-role.md").read_text(encoding="utf-8")
    n, _ = migrate._latest_roles_template(folder)
    dropped = [{"name": "Admin", "id": "catalyst-admin", "actions": ["*"], "owner": "kernel"}]
    (folder / f"TEMPLATE-ROLES-v{n + 1}.json").write_text(json.dumps({"roles": dropped}), encoding="utf-8")
    # 0.109.0 does not add it again; since 0.130.0 every criterion holds the kernel's roles, the kernel's to manage
    step = [s for s in migrate.plan(project, None).steps if s.kind == "identity"]
    assert step and "migration 0.109.0" not in step[0].detail and "migration 0.130.0" in step[0].detail


def test_a_module_migration_a_recorded_move_crossed_lists_its_judgment_steps(tmp_path):
    """The record keeps each module move (`history`), so `migrate --since` lists the steps of a module migration
    keyed to an old kernel version when a move since then crossed its release (BUG-000042); one no move crossed is
    not listed."""
    from catalyst import modules

    project = _home(tmp_path)
    root = load(project).root
    folder = root / "modules" / "example-process" / "migrations"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "migrations.md").write_text(
        "| [`0.83.0/adr.md`](0.83.0/adr.md) | `0.82.0` | `0.83.0` | Module `0.3.0`. Decisions. |\n"
        "| [`0.87.0/dates.md`](0.87.0/dates.md) | `0.86.0` | `0.87.0` | Module `0.9.0`. Dates. |\n",
        encoding="utf-8",
    )
    for name, step in (("0.83.0/adr.md", "offer each decision record"), ("0.87.0/dates.md", "add the dates")):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(f"# m\n\n## Steps\n\n1. **Judgment, with the user:** {step}.\n", encoding="utf-8")
    manifest = root / "modules" / "example-process" / "manifest.json"
    modules.record(root, "example-process", None, None)
    doc = json.loads(manifest.read_text(encoding="utf-8"))
    manifest.write_text(json.dumps({**doc, "version": "0.4.0"}), encoding="utf-8")  # the module moved
    modules.record(root, "example-process", None, None, kernel="0.117.1")
    (entry,) = [e for e in modules.read_record(root) if e["id"] == "example-process"]
    assert [(h["from"], h["to"], h["kernel"]) for h in entry["history"]] == [("0.2.0", "0.4.0", "0.117.1")]
    modules.record(root, "example-process", None, None, kernel="0.117.2")  # no move: history unchanged
    assert len(modules.read_record(root)[0]["history"]) == 1
    steps = [s for s in migrate.plan(project, KERNEL, since="0.117.0").steps if s.kind == "judgment"]
    sources = {s.source for s in steps}
    assert "example-process: migrations/0.83.0/adr.md" in sources  # 0.3.0, crossed by 0.2.0 -> 0.4.0
    assert "example-process: migrations/0.87.0/dates.md" not in sources  # 0.9.0, not crossed


def test_an_identity_pointer_named_by_url_and_realm_gets_its_issuer_once(tmp_path):
    """Migration 0.120.0 (BUG-000057): `IAM/identity.json` names its provider by its issuer; one written from
    catalyst-users' settings (`url` + `realm`) is rewritten with it, every other key kept, journaled, once."""
    project = _home(tmp_path)
    root = load(project).root
    pointer = root / "IAM" / "identity.json"
    pointer.parent.mkdir(parents=True, exist_ok=True)
    old = {"provider": "keycloak", "url": "http://localhost:8080/", "realm": "team", "password_client": "pw-cli"}
    pointer.write_text(json.dumps(old), encoding="utf-8")
    step = [s for s in migrate.plan(project, None).steps if s.kind == "identity"]
    assert step and "by its issuer" in step[0].detail
    _, done = migrate.apply(project, None, "ada", ["one shape for the pointer"], runtime=False)
    assert json.loads(pointer.read_text(encoding="utf-8")) == {
        "provider": "keycloak",
        "issuer": "http://localhost:8080/realms/team",
        "password_client": "pw-cli",
    }
    assert any("by its issuer" in d for d in done)
    assert any(f["path"].endswith("IAM/identity.json") for f in journal_entries(root)[-1]["files"])
    assert not [s for s in migrate.plan(project, None).steps if s.kind == "identity"]


# --- the criterion's old place in its living documents (fw-STRUCTURE-000037-yCNjAMXO, REQ-000131-yCNjAMXO) ---

PLACE = "$HOME/.catalyst/projects/app/criterion/"


def _living_and_history(root: Path) -> dict[str, Path]:
    """A home deployment's files naming `.criterion`: some living, some history."""
    from catalyst_fixtures import artifact, write

    files = {
        "open": write(
            root / "items" / "ITEM-000101-ada-open.md",
            artifact("ITEM-000101-ada", "Open", {"ID": "`ITEM-000101-ada`", "Status": "Open"})
            + "See `.criterion/definitions/item.md` and run `python3 .criterion/bin/catalyst.pyz check`.\n",
        ),
        "done": write(
            root / "items" / "ITEM-000102-ada-done.md",
            artifact("ITEM-000102-ada", "Done", {"ID": "`ITEM-000102-ada`", "Status": "Done"})
            + "Wrote `.criterion/definitions/item.md` then.\n",
        ),
        "bare": write(root / "notes" / "layout.md", "The `.criterion` submodule; the `.criterion/<path>` notation.\n"),
        "other": write(root / "notes" / "other.md", "Not ours: `~/.criterion/x`, `app/.criterion/x`, `b.criterion`.\n"),
        "rule": write(root / "rules" / "extra-rules.md", "### `x-A-000001` The rule\n\nKeep `.criterion/a.md`.\n"),
        "migration": write(root / "notes" / "migrations" / "0.1.0.md", "Create `.criterion/definitions/x.md`.\n"),
        "deployment": write(
            root / "DEPLOYMENT.md",
            "# Deployment\n\nThe CLI is `.criterion/bin/catalyst.pyz`.\n\n"
            "- 2026-09-27 — moved `.criterion/README.md` into the submodule\n",
        ),
    }
    old = root / "items" / "templates"
    write(old / "TEMPLATE-ITEM-v1.md", "Copy to `.criterion/items/`.\n")
    files["latest"] = write(old / "TEMPLATE-ITEM-v2.md", "Copy to `.criterion/items/x.md`.\n")
    files["superseded"] = old / "TEMPLATE-ITEM-v1.md"
    return files


def test_a_living_document_s_paths_under_criterion_are_rewritten_to_its_home_place_once(tmp_path):
    project = _home(tmp_path)
    root = load(project).root
    files = _living_and_history(root)
    steps = migrate.plan(project, None).steps
    rewritten = {s.target for s in steps if s.kind == "reference"}
    assert rewritten == {
        "items/ITEM-000101-ada-open.md",
        "DEPLOYMENT.md",
        "items/templates/TEMPLATE-ITEM-v2.md",
    }
    assert all(s.auto for s in steps if s.kind == "reference")
    before, _ = migrate.apply(project, None, "ada", [])
    assert all(s.taken for s in before.steps if s.kind == "reference")
    text = files["open"].read_text(encoding="utf-8")
    assert f"`{PLACE}definitions/item.md`" in text and f"python3 {PLACE}bin/catalyst.pyz check" in text
    assert ".criterion/" not in text
    deployment = files["deployment"].read_text(encoding="utf-8")
    assert f"The CLI is `{PLACE}bin/catalyst.pyz`." in deployment
    assert "- 2026-09-27 — moved `.criterion/README.md` into the submodule" in deployment  # a dated line: history
    assert f"`{PLACE}items/x.md`" in files["latest"].read_text(encoding="utf-8")
    entry = journal_entries(root)[-1]
    assert (entry["command"], entry["tier"]) == ("catalyst migrate", "chore")
    assert {f["path"].rsplit("/", 1)[-1] for f in entry["files"]} == {
        "ITEM-000101-ada-open.md",
        "DEPLOYMENT.md",
        "TEMPLATE-ITEM-v2.md",
    }
    assert "rewrote" in " ".join(entry["intent"])
    assert [s for s in migrate.plan(project, None).steps if s.kind == "reference"] == []


def test_a_path_rewritten_back_to_what_the_journal_holds_is_recorded(tmp_path):
    """A hand edit put the old path in; `--apply` restores the journaled text, and is not refused as unchanged."""
    project = _home(tmp_path)
    root = load(project).root
    text = f"# Layout\n\nThe CLI is `{PLACE}bin/catalyst.pyz`.\n"
    note = root / "notes" / "layout.md"
    note.parent.mkdir(exist_ok=True)
    note.write_text(text, encoding="utf-8")
    say = ["--command", "/x", "--action", "create", "--artifact", "layout", "--intent", "a note", "--as", "ada"]
    assert main(["--project", str(project), "journal", "append", *say, "--file", str(note)]) == 0
    note.write_text(text.replace(PLACE, ".criterion/"), encoding="utf-8")
    assert ".criterion/notes/layout.md" in journal.unjournaled(load(project))
    migrate.apply(project, None, "ada", [])
    assert note.read_text(encoding="utf-8") == text
    assert ".criterion/notes/layout.md" not in journal.unjournaled(load(project))


OLD_INSTALL = (
    "catalyst.toml",
    "CODE-OF-CONDUCT.md",
    "rules/Rules-of-Rules.md",
    "IAM/identity.json",
    "IAM/signers.jsonl",
)


def _installed_before_0_140(tmp_path) -> tuple[Path, Path]:
    """A deployment whose install journaled five files, as before BUG-000107, all of it committed; and its root."""
    project = _home(tmp_path)
    root = load(project).root
    (shard,) = (root / "development" / "journal").rglob("*.jsonl")
    entries = [json.loads(line) for line in shard.read_text(encoding="utf-8").splitlines()]
    entries[0]["files"] = [f for f in entries[0]["files"] if f["path"].removeprefix(".criterion/") in OLD_INSTALL]
    assert entries[0]["command"] == "catalyst init" and entries[0]["files"]
    shard.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries), encoding="utf-8")
    _commit(root, "as an older catalyst left it")
    return project, root


def _commit(root: Path, why: str) -> None:
    """Commit all of a criterion's working copy."""
    who = ["-c", "user.name=x", "-c", "user.email=x@example.com"]
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(root), *who, "commit", "-qm", why], check=True)


def _about_the_journal(project: Path) -> list[migrate.Step]:
    return [s for s in migrate.plan(project, None).steps if s.target == "development/journal"]


def test_the_files_an_older_install_did_not_journal_are_recorded_once(tmp_path):
    """BUG-000107: from then on, `check` reports a hand edit to any of them."""
    project, root = _installed_before_0_140(tmp_path)
    doc = root / "rules" / "business-rules.md"
    (step,) = _about_the_journal(project)
    assert (step.kind, step.auto) == ("journal", True)
    before, done = migrate.apply(project, None, "ada", [])
    assert [s.taken for s in before.steps if s.kind == "journal"] == [True]
    assert any("the journal did not name" in d for d in done)
    entry = journal_entries(root)[-1]
    assert (entry["command"], entry["artifact"], entry["tier"]) == ("catalyst migrate", migrate.FIRST_RECORD, "chore")
    assert all(f["before"] == f["after"] for f in entry["files"])
    tracked = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"], capture_output=True, text=True, check=True
    ).stdout.split("\0")
    named = {p.removeprefix(".criterion/") for p in journal.last_after(load(project))}
    assert [p for p in tracked if p and p not in named and not p.startswith((".ledger/", "development/journal/"))] == []
    count = len(journal_entries(root))
    assert _about_the_journal(project) == [] and migrate.apply(project, None, "ada", [])[1] == []
    assert len(journal_entries(root)) == count
    assert [i for i in journal.verify(load(project)) if i.level == "error"] == []
    doc.write_text(doc.read_text(encoding="utf-8") + "\nby hand\n", encoding="utf-8")
    assert journal.unjournaled(load(project)) == [f".criterion/rules/{doc.name}"]


def test_a_hand_edit_an_older_install_s_journal_missed_is_left_to_a_person(tmp_path):
    """Recording an edited, a removed or an added file would hide who made the change."""
    project, root = _installed_before_0_140(tmp_path)
    doc = root / "rules" / "business-rules.md"
    doc.write_text(doc.read_text(encoding="utf-8") + "\nby hand\n", encoding="utf-8")
    (root / "ANALYSIS-PLAYBOOK.md").unlink()
    (root / "notes.md").write_text("# Notes\n", encoding="utf-8")
    by_hand = {f"rules/{doc.name}", "ANALYSIS-PLAYBOOK.md", "notes.md"}
    auto, left = _about_the_journal(project)
    assert (auto.kind, left.kind, left.auto, left.checkable) == ("journal", "judgment", False, True)
    migrate.apply(project, None, "ada", [])
    assert not by_hand & {f["path"].removeprefix(".criterion/") for f in journal_entries(root)[-1]["files"]}
    (left,) = _about_the_journal(project)
    assert left.kind == "judgment" and all(f in left.detail for f in by_hand)


def test_a_file_committed_by_hand_after_the_record_is_left_to_a_person(tmp_path):
    """The step is taken once: a file that appears later was not the install's."""
    project, root = _installed_before_0_140(tmp_path)
    migrate.apply(project, None, "ada", [])
    (root / "notes.md").write_text("# Notes\n", encoding="utf-8")
    _commit(root, "by hand")
    (left,) = _about_the_journal(project)
    assert left.kind == "judgment" and "notes.md" in left.detail
    assert migrate.apply(project, None, "ada", [])[1] == []


def test_a_file_git_changed_since_the_install_is_recorded_and_named(tmp_path):
    project, root = _installed_before_0_140(tmp_path)
    doc = root / "rules" / "business-rules.md"
    doc.write_text(doc.read_text(encoding="utf-8") + "\nby hand\n", encoding="utf-8")
    _commit(root, "by hand")
    (step,) = _about_the_journal(project)
    assert step.kind == "journal" and f"rules/{doc.name}" in step.detail
    migrate.apply(project, None, "ada", [])
    assert any(f"rules/{doc.name}" in line for line in journal_entries(root)[-1]["intent"])


def test_history_is_left_as_it_was_written(tmp_path):
    project = _home(tmp_path)
    root = load(project).root
    files = _living_and_history(root)
    kept = {k: files[k].read_text(encoding="utf-8") for k in ("done", "migration", "superseded", "other")}
    journal = {p: p.read_bytes() for p in (root / "development").rglob("*.jsonl")}
    migrate.apply(project, None, "ada", ["the old place, rewritten"])
    assert {k: files[k].read_text(encoding="utf-8") for k in kept} == kept
    assert all(p.read_bytes().startswith(b) for p, b in journal.items())  # the journal only grows


def test_a_bare_mention_a_rule_s_words_and_a_deployed_definition_are_listed_for_a_person(tmp_path):
    project = _home(tmp_path)
    root = load(project).root
    files = _living_and_history(root)
    definition = root / "definitions" / "item.md"
    definition.write_text(definition.read_text(encoding="utf-8") + "\nIn `.criterion/definitions/`.\n", "utf-8")
    frozen = definition.read_text(encoding="utf-8")
    judged = {s.target: s for s in migrate.plan(project, None).steps if s.kind == "judgment" and not s.auto}
    assert {"notes/layout.md", "rules/extra-rules.md", "definitions/item.md"} <= set(judged)
    assert "notes/other.md" not in judged
    assert "rule's words" in judged["rules/extra-rules.md"].detail
    assert "catalyst definition migrate item" in judged["definitions/item.md"].detail
    assert judged["notes/layout.md"].source == "catalyst: the criterion's old place"
    migrate.apply(project, None, "ada", ["the old place, rewritten"])
    assert files["bare"].read_text(encoding="utf-8").count(".criterion") == 2
    assert files["rule"].read_text(encoding="utf-8").endswith("Keep `.criterion/a.md`.\n")
    assert definition.read_text(encoding="utf-8") == frozen


def _quoting(root: Path) -> Path:
    """An open entity quoting the old place on purpose (line 4) beside a path that is out of date (line 5)."""
    from catalyst_fixtures import artifact, write

    return write(
        root / "items" / "ITEM-000103-ada-quote.md",
        artifact("ITEM-000103-ada", "Quote", {"ID": "`ITEM-000103-ada`", "Status": "Open"})
        + "The check reports `.criterion/tests/` as text.\nSee `.criterion/definitions/item.md`.\n",
    )


def _line_of(path: Path, text: str) -> int:
    return next(n for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1) if text in line)


def test_a_kept_line_is_left_as_written_and_no_longer_listed(tmp_path):
    """BUG-000106: `--keep <file>:<n>` keeps a quoted path; the file's other paths are still rewritten."""
    project = _home(tmp_path)
    root = load(project).root
    quote = _quoting(root)
    n = _line_of(quote, "reports")
    done = migrate.keep(project, "ada", [], {f"items/{quote.name}:{n}"})
    assert done == [f"kept items/{quote.name}:{n} as written"]
    kept = json.loads((root / "modules" / "declined.json").read_text(encoding="utf-8"))["references"]
    assert [(k["file"], k["line"], k["by"]) for k in kept] == [
        (f"items/{quote.name}", "The check reports `.criterion/tests/` as text.", "ada")
    ]
    entry = journal_entries(root)[-1]
    assert entry["command"] == "catalyst migrate --keep" and entry["files"][0]["path"].endswith("declined.json")
    step = next(s for s in migrate.plan(project, None).steps if s.target == f"items/{quote.name}")
    assert f"line(s) {n + 1})" in step.detail and f"{n}," not in step.detail
    migrate.apply(project, None, "ada", [])
    text = quote.read_text(encoding="utf-8")
    assert "The check reports `.criterion/tests/` as text." in text
    assert f"See `{PLACE}definitions/item.md`." in text
    assert [s for s in migrate.plan(project, None).steps if s.target == f"items/{quote.name}"] == []


def test_a_kept_line_is_listed_again_once_its_text_changes(tmp_path):
    """BUG-000106: a line is kept by its text: edited, it is a mention like any other."""
    project = _home(tmp_path)
    root = load(project).root
    quote = _quoting(root)
    migrate.keep(project, "ada", [], {f"items/{quote.name}"})  # the whole file: both lines
    assert [s for s in migrate.plan(project, None).steps if s.target == f"items/{quote.name}"] == []
    quote.write_text(quote.read_text(encoding="utf-8").replace("as text.", "as text, still."), encoding="utf-8")
    steps = [s for s in migrate.plan(project, None).steps if s.target == f"items/{quote.name}"]
    assert [s.kind for s in steps] == ["reference"] and f"line(s) {_line_of(quote, 'still')})" in steps[0].detail


def test_keeping_a_line_naming_no_criterion_or_a_file_outside_the_criterion_is_refused(tmp_path):
    project = _home(tmp_path)
    root = load(project).root
    quote = _quoting(root)
    with pytest.raises(migrate.MigrateError, match=r"names no `\.criterion`"):
        migrate.keep(project, "ada", [], {f"items/{quote.name}:1"})
    with pytest.raises(migrate.MigrateError, match="not a file of the criterion"):
        migrate.keep(project, "ada", [], {"../outside.md"})
    assert not (root / "modules" / "declined.json").exists()


def test_keeping_a_line_keeps_the_declined_templates(tmp_path):
    """`modules/declined.json` holds both: writing one part keeps the other."""
    project = _home(tmp_path)
    root = load(project).root
    (root / "modules").mkdir(exist_ok=True)
    (root / "modules" / "declined.json").write_text(json.dumps({"templates": [{"template": "ITEM"}]}), "utf-8")
    quote = _quoting(root)
    migrate.keep(project, "ada", [], {f"items/{quote.name}"})
    doc = json.loads((root / "modules" / "declined.json").read_text(encoding="utf-8"))
    assert doc["templates"] == [{"template": "ITEM"}] and len(doc["references"]) == 2


def test_keep_is_a_run_of_its_own(tmp_path, capsys):
    project = _home(tmp_path)
    quote = _quoting(load(project).root)
    assert main(["--project", str(project), "migrate", "--apply", "--keep", f"items/{quote.name}"]) == 1
    assert "separate runs" in capsys.readouterr().err


def test_the_plan_with_reference_steps_is_valid_json(tmp_path, capsys):
    project = _home(tmp_path)
    _living_and_history(load(project).root)
    assert main(["--project", str(project), "migrate", "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert {"reference", "judgment"} <= {s["kind"] for s in plan["steps"]}
    assert schema_check.problems(plan, schema_check.load("migrate")) == []


# --- migration 0.130.0: each role under its owner (REQ-000134, fw-IDENTITY-000020) --------------
def _held_roles(project: Path, roles: list[dict]) -> Path:
    """A deployment whose latest roles template holds `roles`, as a criterion made before 0.130.0 does."""
    root = load(project).root
    folder = root / "IAM" / "roles" / "templates"
    n, _ = migrate._latest_roles_template(folder)
    (folder / f"TEMPLATE-ROLES-v{n + 1}.json").write_text(json.dumps({"roles": roles}), encoding="utf-8")
    return root


def _before_0_130() -> list[dict]:
    return json.loads((KERNEL / "migrations" / "0.130.0" / "kernel-roles-before-0.130.0.json").read_text())["roles"]


def test_a_template_from_before_0_130_0_holds_the_kernels_roles_and_the_criterions_own(tmp_path):
    from catalyst import check, roles

    project = _home(tmp_path)
    own = {"name": "Auditor", "id": "auditors", "actions": []}
    root = _held_roles(project, [*_before_0_130(), own])
    assert any("was the kernel's before 0.130.0" in p for p in roles.problems(load(project), KERNEL))
    step = [s for s in migrate.plan(project, KERNEL).steps if s.kind == "identity"]
    assert step and "migration 0.130.0" in step[0].detail
    migrate.apply(project, KERNEL, "ada", ["each role under its owner"], runtime=False)
    held = _roles_template(root)
    assert [r["id"] for r in held] == [*KERNEL_IDS, "auditors"]
    assert {r.get("owner") for r in held[:-1]} == {"kernel"} and "owner" not in held[-1]
    assert roles.problems(load(project), KERNEL) == []
    assert not [w for w in check.run(load(project)).warnings if w.startswith("roles:")]
    assert not [s for s in migrate.plan(project, KERNEL).steps if s.kind == "identity"]


def test_a_modules_declared_roles_are_held_under_it_and_a_grant_form_module_keeps_the_former_roles(tmp_path):
    from types import SimpleNamespace

    from catalyst import roles
    from module_loader import RoleGrant

    project = _home(tmp_path)
    root = _held_roles(project, _before_0_130())
    former = sorted(roles.former_kernel_ids(KERNEL))
    old = SimpleNamespace(id="planner", roles=[RoleGrant(former[0], ["/plan"])])  # the grant form: not upgraded yet
    dep = SimpleNamespace(root=root, installed=lambda: [old])
    assert {r["id"] for r in roles.wanted_template(dep, KERNEL)} >= set(former)
    new = SimpleNamespace(id="planner", roles=[RoleGrant(former[0], ["/plan"], "Planner Lead", "full")])
    dep = SimpleNamespace(root=root, installed=lambda: [new])
    wanted = roles.wanted_template(dep, KERNEL)
    assert [(r["id"], r["owner"]) for r in wanted][-1] == (former[0], "planner")
    assert not set(former[1:]) & {r["id"] for r in wanted}


def test_apply_journals_the_signer_s_username_whatever_as_names_them_by(tmp_path, capsys):
    """BUG-000095: `--as "<display name>"` was journaled as typed, opening a second journal folder."""
    project = _home(tmp_path)
    kernel = _kernel(tmp_path, "A line the next kernel adds.")
    root = load(project).root
    folders = {p.name for p in (root / "development" / "journal").iterdir() if p.is_dir()}
    args = ["--project", str(project), "migrate", "--kernel", str(kernel), "--apply"]
    assert main([*args, "--as", "Ada Lovelace"]) == 0
    assert {p.name for p in (root / "development" / "journal").iterdir() if p.is_dir()} == folders
    assert journal_entries(root)[-1]["actor"] == "ada"
    capsys.readouterr()
    assert main([*args, "--as", "Grace Hopper"]) == 1  # not the verified identity: refused, as everywhere
    assert "Grace Hopper" in capsys.readouterr().err
