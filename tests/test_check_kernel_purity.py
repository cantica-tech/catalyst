from pathlib import Path

import check_kernel_purity as ckp


def _write_module(base: Path) -> Path:
    mod = base / "catalyst-example-process"
    (mod / "schemas").mkdir(parents=True)
    (mod / "module.yaml").write_text(
        "id: example-process\n"
        "name: Example Process Module\n"
        "version: 1.0.0\n"
        "description: Fixture module.\n"
        "grounding_type: rule\n"
        "entity_types:\n"
        "  - id: ITEM\n"
        "    schema: schemas/item.yaml\n"
        "commands:\n"
        "  - name: create-item\n"
        "    description: Create an item\n"
        "    spec_path: commands/create-item.md\n"
        "  - name: board\n"
        "    description: The item board\n"
        "templates:\n"
        "  - entity_type: ITEM\n"
        "    template_path: templates/item.template.md\n",
        encoding="utf-8",
    )
    (mod / "schemas" / "item.yaml").write_text(
        "id_prefix: ITEM\nname: Item\nplural_name: Items\nfolder: items\n", encoding="utf-8"
    )
    return mod


def _repo(tmp_path: Path, kernel_text: str) -> Path:
    root = tmp_path / "catalyst"
    (root / "framework" / "kernel").mkdir(parents=True)
    (root / "framework" / "modules").mkdir(parents=True)
    (root / "framework" / "modules" / "catalog.md").write_text(
        "| Id | Repository | Default branch |\n|---|---|---|\n"
        "| `example-process` | `git@example.com:x/catalyst-example-process.git` | `main` |\n",
        encoding="utf-8",
    )
    (root / "framework" / "kernel" / "GUIDE.md").write_text(kernel_text, encoding="utf-8")
    return root


def _run(root: Path):
    ids = ckp.catalog_module_ids(root / "framework" / "modules" / "catalog.md")
    denylists = [ckp.build_denylist(ckp.find_module_dir(i, root)) for i in ids]
    return ckp.check(ckp.scan_files(root), denylists, root)


def test_catalog_ids(tmp_path: Path):
    root = _repo(tmp_path, "")
    assert ckp.catalog_module_ids(root / "framework" / "modules" / "catalog.md") == ["example-process"]


def test_generic_kernel_text_passes(tmp_path: Path):
    _write_module(tmp_path)
    root = _repo(tmp_path, "The active module adds its entity types, e.g. `<PREFIX>-NNNNNN`.\n")
    errors, warnings = _run(root)
    assert errors == [] and warnings == []


def test_module_names_are_errors(tmp_path: Path):
    _write_module(tmp_path)
    root = _repo(
        tmp_path,
        "Create ITEM-000001 with /create-item in items/ from item.template.md.\nThe example-process module.\n",
    )
    errors, _ = _run(root)
    labels = " ".join(errors)
    for expected in (
        "entity prefix 'ITEM'",
        "module command 'create-item'",
        "entity folder 'items'",
        "module template 'item.template.md'",
        "module id 'example-process'",
    ):
        assert expected in labels


def test_entity_names_are_warnings_only(tmp_path: Path):
    _write_module(tmp_path)
    root = _repo(tmp_path, "Each Item has an owner.\n")
    errors, warnings = _run(root)
    assert errors == []
    assert any("entity name 'Item'" in w for w in warnings)


def test_prefix_inside_other_words_is_not_flagged(tmp_path: Path):
    _write_module(tmp_path)
    root = _repo(tmp_path, "ITEMS_TOTAL and SUBITEM are unrelated identifiers.\n")
    errors, _ = _run(root)
    assert errors == []


def test_a_plain_word_command_is_flagged_only_as_a_slash_command(tmp_path: Path):
    _write_module(tmp_path)
    root = _repo(tmp_path, "The board of roadmap R6, on a dashboard/board page.\n")
    errors, _ = _run(root)
    assert errors == []
    (root / "framework" / "kernel" / "GUIDE.md").write_text("Run `/board` to see it.\n", encoding="utf-8")
    errors, _ = _run(root)
    assert any("module command 'board'" in e for e in errors)


ROLES = (
    'roles:\n  - id: item-keeper\n    name: Item Keeper\n    actions: ["/board"]\n  - id: steward\n    name: Steward\n'
)


def test_a_modules_role_named_in_the_kernel_is_reported(tmp_path: Path):
    """REQ-000134, fw-IDENTITY-000020: the kernel names no module's role; its frozen migrations are history."""
    mod = _write_module(tmp_path)
    (mod / "module.yaml").write_text((mod / "module.yaml").read_text(encoding="utf-8") + ROLES, encoding="utf-8")
    root = _repo(tmp_path, "The Item Keeper approves. Grant `item-keeper`.\nA Steward looks.\n")
    (root / "framework" / "kernel" / "migrations" / "0.1.0").mkdir(parents=True)
    (root / "framework" / "kernel" / "migrations" / "0.1.0" / "m.md").write_text("The Item Keeper did it.\n")
    errors, warnings = _run(root)
    assert any("GUIDE.md:1: names module example-process's role 'Item Keeper'" in e for e in errors)
    assert any("GUIDE.md:1: names module example-process's role id 'item-keeper'" in e for e in errors)
    assert any("GUIDE.md:2: mentions module example-process's role 'Steward'" in w for w in warnings)
    assert not [e for e in errors if "migrations" in e]


def test_a_multi_word_role_broken_across_a_line_is_still_found(tmp_path: Path):
    """BUG-000070: a line-by-line scan missed "the Item" / "Keeper"; the plural is the same role."""
    mod = _write_module(tmp_path)
    (mod / "module.yaml").write_text((mod / "module.yaml").read_text(encoding="utf-8") + ROLES, encoding="utf-8")
    root = _repo(tmp_path, "Approved by\nthe Item\nKeepers of the board.\n")
    errors, _ = _run(root)
    assert any("GUIDE.md:2: names module example-process's role 'Item Keeper'" in e for e in errors)


RULES = """# Framework rules

### `fw-STRUCTURE-000001-abcdefgh` A live rule

✅ The Item
Keeper settles it.

### `fw-STRUCTURE-000002-abcdefgh` Another live rule

✅ Settled by the Rule Steward.

**Amended 2026-12-04** (REQ-1): the grant's holders are the Rule Stewards, no longer the Item Keepers.

### `fw-STRUCTURE-000003-abcdefgh` A retired rule 🗑

🗑 retired: kept as history.

The Item Keeper once settled it.

### `fw-STRUCTURE-000004-abcdefgh` A rule after it

✅ Nothing names a module's role here.
"""


def test_the_kernels_rule_documents_are_checked_except_their_history(tmp_path: Path):
    """BUG-000070: the kernel's rules live in catalyst's criterion, which nothing checked; an amendment note and a
    retired rule are history."""
    mod = _write_module(tmp_path)
    (mod / "module.yaml").write_text((mod / "module.yaml").read_text(encoding="utf-8") + ROLES, encoding="utf-8")
    root = _repo(tmp_path, "Generic kernel text.\n")
    criterion = tmp_path / "criterion"
    (criterion / "rules" / "framework").mkdir(parents=True)
    (criterion / "rules" / "domains").mkdir(parents=True)
    (criterion / "rules" / "framework" / "fw-framework-rules.md").write_text(RULES, encoding="utf-8")
    (criterion / "rules" / "domains" / "fw-STRUCTURE-tree.md").write_text("Grant `item-keeper`.\n", encoding="utf-8")
    (criterion / "rules" / "domains" / "br-OTHER.md").write_text("The Item Keeper.\n", encoding="utf-8")  # not fw-
    ids = ckp.catalog_module_ids(root / "framework" / "modules" / "catalog.md")
    denylists = [ckp.build_denylist(ckp.find_module_dir(i, root)) for i in ids]
    errors, _ = ckp.check_rules(criterion, denylists)
    assert sorted(errors) == [
        "rules/domains/fw-STRUCTURE-tree.md:1: names module example-process's role id 'item-keeper'",
        "rules/framework/fw-framework-rules.md:5: names module example-process's role 'Item Keeper'",
    ]
    assert ckp.main(["--rules", str(criterion)], root=root) == 1
