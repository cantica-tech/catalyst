"""The command log: one JSON line per catalyst run, in a log per part (fw-STRUCTURE-000040, REQ-000140).

`CATALYST_HOME` is a fresh directory per test (conftest), so every log starts empty.
TEST-000590 (FR-000603), TEST-000591 (FR-000604); TEST-000592 (FR-000605) is in test_journal_rotation.py.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

import project_file
from catalyst import __main__ as cli, command_log


def _lines(part: str = "catalyst-core") -> list[dict]:
    """Every line of `part`'s log, parsed."""
    path = command_log.log_path(part)
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.fixture(autouse=True)
def _no_part(monkeypatch):
    """No test inherits a part from the shell that runs the suite."""
    monkeypatch.delenv(command_log.ENV, raising=False)


# --- TEST-000590: every run, one masked line; an unwritable log changes nothing -------------


def test_a_run_that_ends_with_a_reported_error_is_logged_with_its_exit_and_error(tmp_path):
    """A subcommand that fails with catalyst's own error (no deployment) logs its exit code and the error."""
    code = cli.main(["--project", str(tmp_path), "backlog"])
    assert code != 0
    (line,) = _lines()
    assert line["exit"] == code
    assert line["command"] == "backlog"
    assert line["argv"] == ["--project", str(tmp_path), "backlog"]
    assert line["part"] == "catalyst-core"
    assert line["error"]
    assert line["duration_ms"] >= 0
    assert datetime.fromisoformat(line["started"]).tzinfo is not None
    assert {"user", "pid", "version", "cwd"} <= line.keys()


def test_a_usage_error_and_version_are_logged_and_secrets_are_masked():
    """argparse's exits (a usage error, `--version`) are logged; a secret's value never is."""
    with pytest.raises(SystemExit):
        cli.main(["no-such-command", "--password", "hunter2", "--client-secret=s3cr3t", "--as", "Ann"])
    with pytest.raises(SystemExit):
        cli.main(["--version"])
    usage, version = _lines()
    assert usage["exit"] == 2
    assert usage["argv"] == ["no-such-command", "--password", "***", "--client-secret=***", "--as", "Ann"]
    assert "hunter2" not in json.dumps(usage) and "s3cr3t" not in json.dumps(usage)
    assert version["exit"] == 0 and "error" not in version


def test_a_run_that_raises_is_logged_then_raises(monkeypatch):
    """An unexpected error is logged with its type and message, and still raised."""

    def boom(argv, failure):
        raise RuntimeError("kaput")

    monkeypatch.setattr(cli, "_run", boom)
    with pytest.raises(RuntimeError):
        cli.main(["check"])
    (line,) = _lines()
    assert line["exit"] == 1
    assert line["error"] == "RuntimeError: kaput"


def test_an_unwritable_log_never_changes_the_outcome(monkeypatch, tmp_path):
    """When the logs folder cannot be made, the command returns what it would have."""
    blocker = tmp_path / "file"
    blocker.write_text("", encoding="utf-8")
    monkeypatch.setattr(command_log, "log_dir", lambda: blocker / "logs")
    code = cli.main(["--project", str(tmp_path), "backlog"])
    assert code != 0
    assert command_log.record(["check"], datetime.now(UTC), 0) is None


# --- TEST-000591: the part ---------------------------------------------------------------


def test_the_part_comes_from_catalyst_log_part(monkeypatch, tmp_path):
    """A client's name, with or without `catalyst-`, names the log; a malformed one falls back to the kernel's."""
    monkeypatch.setenv(command_log.ENV, "ui")
    cli.main(["--project", str(tmp_path), "backlog"])
    monkeypatch.setenv(command_log.ENV, "catalyst-user-management")
    cli.main(["--project", str(tmp_path), "backlog"])
    monkeypatch.setenv(command_log.ENV, "../Evil Name")
    cli.main(["--project", str(tmp_path), "backlog"])
    logs = project_file.home() / "logs"
    assert sorted(p.name for p in logs.iterdir()) == ["catalyst-core", "catalyst-ui", "catalyst-user-management"]
    assert _lines("catalyst-ui")[0]["part"] == "catalyst-ui"


def test_catalyst_task_hands_its_module_part_to_the_task(monkeypatch):
    """`catalyst task` runs its task as the project's module unless the caller already named a part."""
    env = cli._task_env({"module": "software-engineering"})
    assert env[command_log.ENV] == "catalyst-software-engineering"
    assert command_log.ENV not in cli._task_env({})
    monkeypatch.setenv(command_log.ENV, "catalyst-ui")
    assert cli._task_env({"module": "software-engineering"})[command_log.ENV] == "catalyst-ui"


# TEST-000592 (rotation by time or size, zipped): tests/test_journal_rotation.py.
