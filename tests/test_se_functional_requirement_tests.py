"""The software-engineering module's rr-SE-006 on this kernel (REQ-000135): a
requirement completes only once each functional requirement links its tests,
and a test is `Passing` only with its last successful run. Runs on the
module's checkout beside catalyst, skipped without it."""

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


PLACEHOLDER = re.compile(r"^- \*\*Tests\*\*: \*\(once the steps are done[^\n]*$", re.M)


def _requirement_with_its_step_done(dep, capsys) -> tuple[str, Path]:
    rule = _rule(dep)
    req_id, req = _new(
        dep,
        capsys,
        "REQ",
        "--title",
        "Log in",
        "--field",
        f"Targets={rule}",
        "--field",
        "Domain=AUTH",
        "--command",
        "/create-req",
        "--tier",
        "feature",
    )
    step_id, _ = _new(
        dep,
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
    code, out = _run(
        dep,
        capsys,
        "status",
        "set",
        step_id,
        "done",
        "--force",
        "--as",
        "ada",
        "--command",
        "/create-step",
        "--tier",
        "feature",
    )
    assert code == 0, out
    return req_id, req


def test_the_requirement_template_ends_each_functional_requirement_with_its_tests(se, capsys):
    """Requirement 3: the template's functional-requirement block asks for its tests."""
    _, req = _requirement_with_its_step_done(se, capsys)
    section = req.read_text(encoding="utf-8").split("## Functional requirements", 1)[1].split("\n## ", 1)[0]
    assert "### Requirement 1" in section and PLACEHOLDER.search(section)
    assert "rr-SE-006" in section


def test_a_requirement_completes_only_once_each_functional_requirement_links_its_tests(se, capsys):
    """Requirement 3: `Completed` is refused while a functional requirement links no test."""
    req_id, req = _requirement_with_its_step_done(se, capsys)
    code, out = _run(se, capsys, "status", "set", req_id, "Completed", "--through", "--as", "ada")
    assert code == 1 and "`### Requirement 1 — <short title>` (in `## Functional requirements`) has no `Tests`" in out
    req.write_text(
        PLACEHOLDER.sub(
            "- **Tests**: [tests/test_login.py > test_logs_in](tests/test_login.py) — passed 2026-12-09",
            req.read_text(encoding="utf-8"),
        ),
        encoding="utf-8",
    )
    code, out = _run(se, capsys, "status", "set", req_id, "Completed", "--through", "--as", "ada")
    assert code == 0, out


def test_the_rule_and_the_procedure_are_deployed(se):
    """Requirement 3: rr-SE-006 is in the deployed rules of rules, and the code of
    conduct writes the tests once a requirement's last step is done."""
    assert "A requirement's tests answer its functional requirements one by one" in (
        se.root / "rules" / "Rules-of-Rules.md"
    ).read_text(encoding="utf-8")
    conduct = (se.root / "CODE-OF-CONDUCT.md").read_text(encoding="utf-8")
    assert "When a requirement's last step becomes `done`" in conduct
    assert "fill `Location`" in conduct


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
