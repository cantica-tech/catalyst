"""The software-engineering module's functional requirements on this kernel (REQ-000135, REQ-000136): each
functional requirement is an `FR-` entity of its requirement, its tests list it, it is `Verified` only by its
passing tests or `Not testable` with the reason why, a requirement completes only once they are closed, and the 5.0.0
migration extracts them from existing requirements. A test is `Passing` only with its last successful run. Runs on
the module's checkout beside catalyst, skipped without it."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

SIBLING = Path(__file__).resolve().parents[2] / "catalyst-software-engineering"


@pytest.fixture
def se(tmp_path, capsys):
    """A fresh install of the module's checkout, its `kernel_version` relaxed to this kernel."""
    from catalyst.deployment import load
    from catalyst.init import init
    from test_catalyst_init import request

    if not (SIBLING / "module.yaml").is_file():
        pytest.skip("catalyst-software-engineering is not checked out beside catalyst")
    module = tmp_path / "se-module"
    shutil.copytree(SIBLING, module, ignore=shutil.ignore_patterns(".git"))
    manifest = module / "module.yaml"
    manifest.write_text(
        re.sub(r"^kernel_version: .*$", 'kernel_version: ">=0.0.0"', manifest.read_text(encoding="utf-8"), flags=re.M),
        encoding="utf-8",
    )
    req = request(tmp_path, module_id="software-engineering", module=module)
    init(req)
    capsys.readouterr()
    return load(req.project)


def _rule(dep) -> str:
    """One rule and its domain, so a requirement and a test have something to target."""
    from catalyst_fixtures import USERID

    rule = f"br-AUTH-000001-{USERID}"
    rules = dep.root / "rules" / "business-rules.md"
    rules.write_text(
        rules.read_text(encoding="utf-8") + f"\n### `{rule}` Login flow\n\n**Status:** ✅\n", encoding="utf-8"
    )
    index = dep.root / "rules" / "domains" / "domains.md"
    index.write_text(
        index.read_text(encoding="utf-8")
        + "\n| Code | Document | Defined |\n|---|---|---|\n| [`AUTH`](br-AUTH-authentication.md) | rules/business-rules.md"
        " | 2026-01-01 |\n",
        encoding="utf-8",
    )
    return rule


def _run(dep, capsys, *args: str) -> tuple[int, str]:
    from catalyst.__main__ import main

    capsys.readouterr()
    code = main(["--project", str(dep.project_root), *args])
    out = capsys.readouterr()
    return code, out.out + out.err


def _new(dep, capsys, *args: str) -> tuple[str, Path]:
    """The new artifact's full ID and file."""
    code, out = _run(dep, capsys, "new", *args, "--as", "ada")
    assert code == 0, out
    art_id, path = out.split()[:2]
    return art_id, Path(path)


def _set_field(path: Path, name: str, value: str) -> None:
    text = path.read_text(encoding="utf-8")
    text, n = re.subn(rf"^\| \*\*{re.escape(name)}\*\* \|.*\|$", f"| **{name}** | {value} |", text, flags=re.M)
    assert n == 1, name
    path.write_text(text, encoding="utf-8")


def _status(dep, capsys, ent: str, state: str) -> tuple[int, str]:
    return _run(dep, capsys, "status", "set", ent, state, "--through", "--as", "ada", "--intent", "the test moves it")


def _requirement(dep, capsys, title: str = "Log in") -> tuple[str, Path]:
    return _new(
        dep,
        capsys,
        "REQ",
        "--title",
        title,
        "--field",
        f"Targets={_rule(dep)}",
        "--field",
        "Domain=AUTH",
        "--command",
        "/create-req",
        "--tier",
        "feature",
    )


def _fr(dep, capsys, req_id: str, title: str = "The login form") -> tuple[str, Path]:
    return _new(
        dep,
        capsys,
        "FR",
        "--title",
        title,
        "--field",
        f"Requirement={req_id}",
        "--command",
        "/create-fr",
        "--tier",
        "feature",
    )


def _test(dep, capsys, fr_id: str | None = None, title: str = "Logs in") -> tuple[str, Path]:
    from catalyst_fixtures import USERID

    fields = ["--field", f"Targets=br-AUTH-000001-{USERID}", "--field", "Domain=AUTH"]
    if fr_id:
        fields += ["--field", f"Functional requirements={fr_id}"]
    return _new(dep, capsys, "TEST", "--title", title, *fields, "--command", "/create-test", "--tier", "feature")


def _row(path: Path, name: str) -> str:
    m = re.search(rf"^\| \*\*{re.escape(name)}\*\* \|(.*)\|$", path.read_text(encoding="utf-8"), re.M)
    return m.group(1).strip() if m else ""


def _passing(dep, capsys, test_id: str, test: Path) -> None:
    _set_field(test, "Location", "[tests/test_login.py > test_logs_in](tests/test_login.py)")
    _set_field(test, "Last passed", "2026-12-10 — pytest tests/test_login.py -k test_logs_in")
    code, out = _status(dep, capsys, test_id, "Passing")
    assert code == 0, out


def test_a_functional_requirement_is_an_entity_of_its_requirement(se, capsys):
    """REQ-000136 requirement 2: an `FR-` names its requirement, which lists it back; it inherits its grounding."""
    req_id, req = _requirement(se, capsys)
    fr_id, fr = _fr(se, capsys, req_id)
    assert fr_id.startswith("FR-") and fr.parent.name == "functional-requirements"
    assert fr_id in _row(req, "Functional requirements")
    text = fr.read_text(encoding="utf-8")
    for heading in ("## Source rules", "## Description", "## Acceptance criteria", "## Why no test"):
        assert heading in text
    assert "| **Targets** |" not in text  # grounded through its requirement
    assert "| **Tests** |" not in req.read_text(encoding="utf-8")  # a requirement names no test


def test_a_test_lists_the_functional_requirements_it_verifies_and_is_shown_under_the_first(se, capsys):
    """REQ-000136 requirement 3: a test names functional requirements, never a whole requirement."""
    from catalyst import views
    from catalyst.corpus import load_corpus
    from catalyst.deployment import load

    req_id, _ = _requirement(se, capsys)
    fr_id, fr = _fr(se, capsys, req_id)
    test_id, test = _test(se, capsys, fr_id)
    assert test_id in _row(fr, "Tests")
    assert fr_id in _row(test, "Functional requirements") and "| **Requirements** |" not in test.read_text("utf-8")
    dep = load(se.project_root)
    assert views.graph(dep, load_corpus(dep))["types"]["TEST"]["parent_field"] == "Functional requirements"


def test_a_functional_requirement_is_verified_only_by_its_passing_tests(se, capsys):
    """REQ-000136 requirement 2: `Verified` needs tests, all `Passing` (rr-SE-006)."""
    req_id, _ = _requirement(se, capsys)
    fr_id, _ = _fr(se, capsys, req_id)
    code, out = _status(se, capsys, fr_id, "Verified")
    assert code == 1 and "`Tests` is empty" in out
    test_id, test = _test(se, capsys, fr_id)
    code, out = _status(se, capsys, fr_id, "Verified")
    assert code == 1 and test_id in out
    _passing(se, capsys, test_id, test)
    code, out = _status(se, capsys, fr_id, "Verified")
    assert code == 0, out


def test_a_functional_requirement_with_no_test_closes_not_testable_saying_why(se, capsys):
    """REQ-000136 requirement 4: rr-SE-007, `Not testable` only with its `## Why no test` written."""
    req_id, _ = _requirement(se, capsys)
    fr_id, fr = _fr(se, capsys, req_id)
    code, out = _status(se, capsys, fr_id, "Not testable")
    assert code == 1 and "Why no test" in out
    text = fr.read_text(encoding="utf-8")
    head = text.split("## Why no test", 1)[0]
    fr.write_text(head + "## Why no test\n\nA layout judgment: checked by eye at each release.\n", encoding="utf-8")
    code, out = _status(se, capsys, fr_id, "Not testable")
    assert code == 0, out


def test_a_requirement_completes_only_once_its_functional_requirements_are_closed(se, capsys):
    """REQ-000136 requirement 3: the requirement's `Completed` guard reads its functional requirements."""
    req_id, _ = _requirement(se, capsys)
    step_id, _ = _new(
        se,
        capsys,
        "STEP",
        "--title",
        "Build it",
        "--field",
        f"Parent={req_id}",
        "--command",
        "/create-step",
        "--tier",
        "feature",
    )
    _run(se, capsys, "status", "set", step_id, "done", "--force", "--as", "ada", "--intent", "the test closes it")
    fr_id, _ = _fr(se, capsys, req_id)
    code, out = _status(se, capsys, req_id, "Completed")
    assert code == 1 and fr_id in out
    assert _status(se, capsys, fr_id, "Dropped")[0] == 0
    code, out = _status(se, capsys, req_id, "Completed")
    assert code == 0, out


def test_the_requirement_template_lists_its_functional_requirements(se, capsys):
    """REQ-000136 requirement 3: the template's section lists `FR-` lines, no subsection to fill."""
    _, req = _requirement(se, capsys)
    section = req.read_text(encoding="utf-8").split("## Functional requirements", 1)[1].split("\n## ", 1)[0]
    assert "- `FR-NNNNNN` — <short title>" in section and "rr-SE-006" in section
    assert "### Requirement 1" not in section


def test_the_rules_and_the_procedure_are_deployed(se):
    """REQ-000136 requirement 4: rr-SE-006 amended and rr-SE-007 in the deployed rules of rules; the code of conduct
    creates the functional requirements and their planned tests with the requirement."""
    rules = (se.root / "rules" / "Rules-of-Rules.md").read_text(encoding="utf-8")
    assert "A requirement's functional requirements are entities, each with its tests" in rules
    assert "` No test: say why" in rules and "rr-SE-000007" in rules
    conduct = (se.root / "CODE-OF-CONDUCT.md").read_text(encoding="utf-8")
    assert "When the user enters `/create fr <REQ-id>: ...`" in conduct
    assert "When a requirement's last step becomes `done`" in conduct and "fill `Location`" in conduct.replace(
        "Fill each `TEST-`'s `Location`", "fill `Location`"
    )


def test_a_test_records_its_location_and_is_passing_only_with_its_last_run(se, capsys):
    """Requirement 4: `Location` and `Last passed`, the latter needed to be `Passing`."""
    rule = _rule(se)
    test_id, test = _new(
        se,
        capsys,
        "TEST",
        "--title",
        "Logs in",
        "--field",
        f"Targets={rule}",
        "--field",
        "Domain=AUTH",
        "--command",
        "/create-test",
        "--tier",
        "feature",
    )
    text = test.read_text(encoding="utf-8")
    assert "| **Location** |" in text and "| **Last passed** |" in text
    code, out = _run(se, capsys, "status", "set", test_id, "Passing", "--through", "--as", "ada")
    assert code == 1 and "`Last passed` is empty" in out
    _set_field(test, "Location", "[tests/test_login.py > test_logs_in](tests/test_login.py)")
    _set_field(test, "Last passed", "2026-12-09 — pytest tests/test_login.py -k test_logs_in")
    code, out = _run(se, capsys, "status", "set", test_id, "Passing", "--through", "--as", "ada")
    assert code == 0, out


MIGRATION = SIBLING / "migrations" / "0.134.0" / "extract_functional_requirements.py"
SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _migration():
    """The module's 5.0.0 migration script, imported."""
    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location("extract_functional_requirements", MIGRATION)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _rows_before_signature(path: Path, rows: dict[str, str]) -> None:
    """Add field rows of the 4.x shape, which 5.0.0 no longer declares."""
    text = path.read_text(encoding="utf-8")
    for name, value in rows.items():
        text = text.replace("| **Signed-off-by** |", f"| **{name}** | {value} |\n| **Signed-off-by** |", 1)
    path.write_text(text, encoding="utf-8")


def _old_section(path: Path, body: str) -> None:
    """Write a 4.x `## Functional requirements` section."""
    text = path.read_text(encoding="utf-8")
    head, rest = text.split("## Functional requirements", 1)
    path.write_text(head + "## Functional requirements\n\n" + body + "\n## " + rest.split("\n## ", 1)[1], "utf-8")


def _section(path: Path) -> str:
    return path.read_text(encoding="utf-8").split("## Functional requirements", 1)[1].split("\n## ", 1)[0]


def test_the_migration_extracts_functional_requirements_and_plans_their_tests(se, capsys, monkeypatch):
    """REQ-000136 requirement 5: both section shapes, named tests moved, a test planned for the others, states."""
    req_id, req = _requirement(se, capsys)
    kept_id, kept = _test(se, capsys, title="Logs in with a password")
    whole_id, whole = _test(se, capsys, title="The whole login")
    _old_section(
        req,
        "Two of them.\n\n### Requirement 1 — The login form\n\n- **Source rule(s)**: `br-AUTH-000001`\n"
        "- **Application area**: the login screen\n- **Description**: a user logs in with a password.\n"
        "- **Acceptance criteria**:\n  - a right password logs in\n  - a wrong one is refused\n"
        f"- **Tests**: `{kept_id}`\n\n### Requirement 2 — Logging out\n\n- **Description**: a user logs out.\n",
    )
    _rows_before_signature(req, {"Tests": f"`{kept_id}`, `{whole_id}`"})
    for test in (kept, whole):
        _rows_before_signature(test, {"Requirements": f"`{req_id}`"})
    _, done = _requirement(se, capsys, "Reset a password")
    _old_section(done, "1. A reset link is mailed; it names the account.\n2. **The link expires.** After an hour.\n")
    _set_field(done, "Status", "Completed")
    _, fresh = _requirement(se, capsys, "Sign up")
    fresh_text = fresh.read_text(encoding="utf-8")

    mod = _migration()
    monkeypatch.chdir(se.project_root)
    argv = ["--criterion", str(se.root), "--pyz", str(SCRIPTS), "--as", "ada"]
    before = req.read_text(encoding="utf-8")
    assert mod.main(argv) == 0
    assert "would migrate 2 requirement(s), 4 functional requirement(s)" in capsys.readouterr().out
    assert req.read_text(encoding="utf-8") == before  # a preview writes nothing

    assert mod.main([*argv, "--apply"]) == 0, capsys.readouterr()
    capsys.readouterr()
    frs = re.findall(r"FR-\d{6}-\w{8}", _row(req, "Functional requirements"))
    assert len(frs) == 2 and "| **Tests** |" not in req.read_text(encoding="utf-8")
    section = _section(req)
    assert "Two of them." in section and f"- `{frs[0]}` — The login form" in section
    assert f"- `{frs[1]}` — Logging out" in section and "### " not in section
    form = next((se.root / "functional-requirements").glob(f"{frs[0].rsplit('-', 1)[0]}-*.md"))
    text = form.read_text(encoding="utf-8")
    assert "a wrong one is refused" in text and "the login screen" in text and "a user logs in" in text
    assert kept_id in _row(form, "Tests") and whole_id in _row(form, "Tests")
    assert "| **Requirements** |" not in kept.read_text(encoding="utf-8")
    assert _row(kept, "Functional requirements") == f"`{frs[0]}`"
    assert frs[0] in _row(whole, "Functional requirements") and frs[1] in _row(whole, "Functional requirements")

    done_frs = re.findall(r"FR-\d{6}-\w{8}", _row(done, "Functional requirements"))
    assert len(done_frs) == 2
    for fr_id in done_frs:
        fr = next((se.root / "functional-requirements").glob(f"{fr_id.rsplit('-', 1)[0]}-*.md"))
        assert _row(fr, "Status") == "Specified"  # completed, but no passing test verifies it yet
        planned = re.findall(r"TEST-\d{6}-\w{8}", _row(fr, "Tests"))
        assert len(planned) == 1
        test = next((se.root / "tests").glob(f"{planned[0].rsplit('-', 1)[0]}-*.md"))
        assert _row(test, "Status") == "Draft" and "Planned for" in test.read_text(encoding="utf-8")
    assert "- `" in _section(done) and "The link expires" in _section(done)
    assert fresh.read_text(encoding="utf-8") == fresh_text  # the unfilled template is not a functional requirement

    _, out = _run(se, capsys, "check")  # nothing it reports is about what the migration wrote
    assert not [x for x in out.splitlines() if re.search(r"FR-|TEST-|functional-requirements|tests/", x)], out
    assert mod.main(argv) == 0
    assert "would migrate 0 requirement(s)" in capsys.readouterr().out


def test_the_migration_links_a_test_older_than_5_and_finishes_a_requirement_it_left(se, capsys, monkeypatch):
    """BUG-000081: a 4.x test (`Requirements`, no `Functional requirements`) is linked; a re-run reuses the FR."""
    req_id, req = _requirement(se, capsys)
    old_id, old = _test(se, capsys, title="Logs in with a password")
    text = old.read_text(encoding="utf-8")
    row = r"^\| \*\*Functional requirements\*\* \|.*\|$"
    text, n = re.subn(row, f"| **Requirements** | `{req_id}` |", text, flags=re.M)
    assert n == 1
    old.write_text(text, encoding="utf-8")
    code, out = _run(
        se,
        capsys,
        "journal",
        "append",
        "--command",
        "/create-test",
        "--action",
        "update",
        "--artifact",
        old_id,
        "--file",
        str(old),
        "--intent",
        "its 4.x shape",
        "--as",
        "ada",
    )
    assert code == 0, out
    _old_section(
        req,
        "### Requirement 1 — The login form\n\n- **Description**: a user logs in with a password.\n\n"
        "### Requirement 2 — Logging out\n\n- **Description**: a user logs out.\n",
    )
    _rows_before_signature(req, {"Tests": f"`{old_id}`"})
    left_id, _ = _fr(se, capsys, req_id)  # what a run that stopped half-way left: the first FR, nothing else

    mod = _migration()
    monkeypatch.chdir(se.project_root)
    argv = ["--criterion", str(se.root), "--pyz", str(SCRIPTS), "--as", "ada"]
    assert mod.main(argv) == 0
    assert f"(reuse {left_id})" in capsys.readouterr().out
    assert mod.main([*argv, "--apply"]) == 0, capsys.readouterr()
    capsys.readouterr()

    frs = re.findall(r"FR-\d{6}-\w{8}", _row(req, "Functional requirements"))
    assert len(frs) == 2 and frs[0] == left_id
    assert len(list((se.root / "functional-requirements").glob("FR-*.md"))) == 2  # no duplicate
    assert "| **Requirements** |" not in old.read_text(encoding="utf-8")
    assert left_id in _row(old, "Functional requirements") and frs[1] in _row(old, "Functional requirements")
    assert "a user logs in with a password" in next(
        (se.root / "functional-requirements").glob(f"{left_id.rsplit('-', 1)[0]}-*.md")
    ).read_text(encoding="utf-8")
