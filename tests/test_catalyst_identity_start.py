"""`catalyst identity start`, `catalyst identity stop` and the catalyst-users runs log (fw-IDENTITY-000018, REQ-000130,
REQ-000137, REQ-000154).

Docker is never run: `services.start` and `services.containers` take the runner, and the CLI's tests patch it.
`CATALYST_HOME` is a fresh directory per test (conftest), so the log starts empty.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from catalyst import services
from catalyst.__main__ import main

STARTED = "2026-11-30T16:46:24.332263636Z"


def _checkout(root: Path) -> Path:
    """A minimal catalyst-users checkout: its compose.yaml beside the realm it imports."""
    (root / "keycloak").mkdir(parents=True)
    (root / "keycloak" / "realm-catalyst.json").write_text("{}", encoding="utf-8")
    (root / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    return root


class Docker:
    """A stand-in for `subprocess.run` answering the docker commands services runs."""

    def __init__(
        self,
        cwd: Path | None = None,
        up: int = 0,
        started: str | None = STARTED,
        missing: bool = False,
        running: bool = False,
        daemon: bool = True,
        desktop: bool = True,
        context: str = "desktop-linux",
    ):
        """`running`: the container is already up (started by hand) before any `compose up`. `daemon`: Docker answers;
        when not, it does once Docker Desktop is started, if `desktop` (installed). `context`: the docker context."""
        self.daemon, self.desktop, self.context = daemon, desktop, context
        self.cwd, self.up, self.started, self.missing, self.running = cwd, up, started, missing, running
        self.calls: list[tuple[list[str], str | None]] = []

    def __call__(self, argv, cwd=None, **_):
        self.calls.append((list(argv), cwd))
        if self.missing:
            raise FileNotFoundError("docker")
        if argv[:2] == ["docker", "version"]:
            return SimpleNamespace(returncode=0 if self.daemon else 1, stdout="", stderr="")
        if argv[:2] == ["docker", "context"]:
            return SimpleNamespace(returncode=0, stdout=self.context + "\n", stderr="")
        if argv[:2] == ["docker", "desktop"]:
            self.daemon = self.daemon or self.desktop
            return SimpleNamespace(returncode=0 if self.desktop else 1, stdout="", stderr="")
        if argv[:2] == ["docker", "compose"]:
            if argv[2:] == ["stop"]:  # the stop answers what `up` was told to; a successful one ends the container
                self.running = self.running and self.up != 0
            else:
                self.running = self.running or self.up == 0
            return SimpleNamespace(returncode=self.up, stdout="", stderr="" if self.up == 0 else "daemon not running")
        if argv[:2] == ["docker", "ps"]:
            return SimpleNamespace(returncode=0, stdout="abc\n" if self.running and self.cwd else "", stderr="")
        if argv[:2] == ["docker", "inspect"]:
            labels = {
                "com.docker.compose.project.working_dir": str(self.cwd),
                "com.docker.compose.project.config_files": str(Path(str(self.cwd)) / "compose.yaml"),
            }
            body = [{"Config": {"Labels": labels}, "State": {"StartedAt": self.started}}]
            return SimpleNamespace(returncode=0, stdout=json.dumps(body), stderr="")
        raise AssertionError(argv)


def _always(_issuer, _wait):
    return True


def _always_docker(_run):
    return True


@pytest.fixture(autouse=True)
def _no_docker_host(monkeypatch):
    """The machine's own DOCKER_HOST never decides a test."""
    monkeypatch.delenv("DOCKER_HOST", raising=False)


def test_a_start_runs_compose_in_the_checkout_and_is_logged(tmp_path):
    where = _checkout(tmp_path / "catalyst-users")
    docker = Docker(cwd=where)
    entry = services.start(where, wait=5, run=docker, ready=_always)
    assert (["docker", "compose", "up", "-d"], str(where)) in docker.calls
    assert services.log_path().parts[-4:] == ("services", "catalyst-users", "logs", "runs.log")
    logged = services.runs()
    assert logged == [entry]
    assert entry["how"] == "catalyst identity start"
    assert entry["command"] == ["docker", "compose", "up", "-d"]
    assert entry["cwd"] == str(where) and entry["exit"] == 0
    assert entry["started_at"] == STARTED and entry["ready"] is True
    assert entry["at"].endswith("Z") and entry["user"]


def test_the_next_start_reuses_the_last_directory(tmp_path):
    where = _checkout(tmp_path / "catalyst-users")
    services.start(where, wait=0, run=Docker(cwd=where), ready=_always)
    docker = Docker(cwd=where)
    again = services.start(None, wait=0, run=docker, ready=_always)
    assert again["cwd"] == str(where) and again["ready"] is None
    assert len(services.runs()) == 2
    assert services.last_run() == again


def test_no_directory_or_not_a_checkout_is_refused_before_running(tmp_path):
    docker = Docker()
    with pytest.raises(services.ServiceError, match="--dir"):
        services.start(None, run=docker, ready=_always)
    (tmp_path / "elsewhere").mkdir()
    with pytest.raises(services.ServiceError, match="not a catalyst-users checkout"):
        services.start(tmp_path / "elsewhere", run=docker, ready=_always)
    assert docker.calls == [] and services.runs() == []


def test_a_failed_start_and_a_missing_docker_are_logged_with_their_exit(tmp_path):
    where = _checkout(tmp_path / "catalyst-users")
    failed = services.start(where, run=Docker(cwd=where, up=1), ready=_always)
    assert failed["exit"] == 1 and "daemon not running" in failed["error"] and failed["ready"] is None
    missing = services.start(where, run=Docker(missing=True), ready=_always)
    assert missing["exit"] == services.MISSING and missing["error"] == "docker is not installed"
    assert [e["exit"] for e in services.runs()] == [1, services.MISSING]


def test_a_start_made_by_hand_is_logged_as_observed_once(tmp_path):
    where = _checkout(tmp_path / "catalyst-users")
    docker = Docker(cwd=where, running=True)
    added = services.record_observed(docker)
    assert len(added) == 1
    seen = added[0]
    assert seen["how"] == "observed" and seen["command"] is None and seen["user"] is None
    assert seen["cwd"] == str(where) and seen["started_at"] == STARTED
    assert services.record_observed(docker) == []  # the same start is logged once
    later = Docker(cwd=where, started="2026-11-30T18:00:00Z", running=True)
    assert len(services.record_observed(later)) == 1


def test_catalyst_s_own_start_is_not_logged_again_as_observed(tmp_path):
    where = _checkout(tmp_path / "catalyst-users")
    services.start(where, wait=0, run=Docker(cwd=where), ready=_always)
    assert services.record_observed(Docker(cwd=where, running=True)) == []
    assert len(services.runs()) == 1


def test_a_start_by_hand_before_catalyst_s_is_logged_first(tmp_path):
    where = _checkout(tmp_path / "catalyst-users")
    services.start(where, wait=0, run=Docker(cwd=where, running=True), ready=_always)
    assert [e["how"] for e in services.runs()] == ["observed", "catalyst identity start"]


def test_a_container_from_another_directory_is_not_catalyst_users(tmp_path):
    other = tmp_path / "deploy"
    other.mkdir()
    assert services.record_observed(Docker(cwd=other, running=True)) == []


def test_a_realm_that_never_answers_is_not_ready():
    clock = iter([0.0, 1.0, 3.0, 5.0, 7.0])

    def refuse(*_a, **_k):
        raise OSError("connection refused")

    assert services.realm_ready("http://x", 4, opener=refuse, sleep=lambda _s: None, clock=lambda: next(clock)) is False


def test_the_cli_starts_logs_and_prints_the_last_run(tmp_path, monkeypatch, capsys):
    where = _checkout(tmp_path / "catalyst-users")
    monkeypatch.setattr(subprocess, "run", Docker(cwd=where))
    monkeypatch.setattr(services.shutil, "which", lambda _n: "/usr/bin/docker")
    monkeypatch.setattr(services, "realm_ready", _always)
    monkeypatch.setattr(
        services.start, "__defaults__", (services.DEFAULT_ISSUER, 90.0, subprocess.run, _always, _always_docker)
    )
    monkeypatch.setattr(services.containers, "__defaults__", (subprocess.run,))
    monkeypatch.setattr(services.record_observed, "__defaults__", (subprocess.run,))
    monkeypatch.chdir(tmp_path)
    assert main(["identity", "start", "--dir", str(where)]) == 0
    assert "catalyst-users ready" in capsys.readouterr().out
    assert main(["identity", "start", "--last"]) == 0
    assert f"in {where}: docker compose up -d" in capsys.readouterr().out


def test_the_cli_says_when_nothing_is_logged(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(services.shutil, "which", lambda _n: None)
    monkeypatch.chdir(tmp_path)
    assert main(["identity", "start", "--last"]) == 1
    assert "no catalyst-users start is logged" in capsys.readouterr().err
    assert main(["identity", "start"]) == 1
    assert "--dir" in capsys.readouterr().err


# Docker not running (REQ-000154-yCNjAMXO)

DESKTOP_START = ["docker", "desktop", "start", "--detach"]
UP = ["docker", "compose", "up", "-d"]


def _ran(docker: Docker) -> list[list[str]]:
    """The commands `docker` was given, without where they ran."""
    return [argv for argv, _ in docker.calls]


def test_a_start_with_docker_down_opens_docker_desktop_then_starts(tmp_path):
    where = _checkout(tmp_path / "catalyst-users")
    docker = Docker(cwd=where, daemon=False)
    entry = services.start(where, run=docker, ready=_always)
    ran = _ran(docker)
    assert ran.index(DESKTOP_START) < ran.index(UP)
    assert entry["exit"] == 0 and entry["ready"] is True and entry["opened_docker"] is True
    assert services.runs() == [entry]


def test_a_start_with_docker_running_never_opens_docker_desktop(tmp_path):
    where = _checkout(tmp_path / "catalyst-users")
    docker = Docker(cwd=where)
    entry = services.start(where, run=docker, ready=_always)
    assert DESKTOP_START not in _ran(docker) and "opened_docker" not in entry


def test_docker_that_cannot_be_opened_is_said_plainly_and_nothing_runs(tmp_path):
    where = _checkout(tmp_path / "catalyst-users")
    docker = Docker(cwd=where, daemon=False, desktop=False)
    entry = services.start(where, run=docker, ready=_always)
    assert UP not in _ran(docker)
    assert entry["exit"] is None and entry["error"] == services.DOCKER_DOWN and "opened_docker" not in entry
    assert services.runs() == [entry]


def test_docker_opened_but_never_answering_is_said_plainly_and_nothing_runs(tmp_path):
    where = _checkout(tmp_path / "catalyst-users")
    docker = Docker(cwd=where, daemon=False)
    entry = services.start(where, run=docker, ready=_always, docker_ready=lambda _run: False)
    assert UP not in _ran(docker)
    assert entry["exit"] is None and entry["error"] == services.DOCKER_DOWN and entry["opened_docker"] is True


@pytest.mark.parametrize(("context", "host"), [("colima", ""), ("remote-host", ""), ("default", "ssh://elsewhere")])
def test_docker_desktop_is_not_opened_for_another_docker(monkeypatch, context, host):
    if host:
        monkeypatch.setenv("DOCKER_HOST", host)
    docker = Docker(daemon=False, context=context)
    assert services.open_docker_desktop(docker) is False
    assert DESKTOP_START not in _ran(docker)


def test_waiting_for_docker_asks_until_it_answers_or_the_time_is_up():
    docker = Docker(daemon=False)

    def appear(_seconds):
        docker.daemon = True

    assert services.wait_for_docker(docker, 10, sleep=appear, clock=lambda: 0.0) is True
    clock = iter([0.0, 2.0, 5.0])
    down = Docker(daemon=False)
    assert services.wait_for_docker(down, 4, sleep=lambda _s: None, clock=lambda: next(clock)) is False


def test_a_docker_that_holds_the_question_does_not_answer():
    def hang(argv, **_):
        raise subprocess.TimeoutExpired(argv, 5)

    assert services.docker_answers(hang) is False


def test_the_cli_says_docker_is_not_running(tmp_path, monkeypatch, capsys):
    where = _checkout(tmp_path / "catalyst-users")
    docker = Docker(cwd=where, daemon=False, desktop=False)
    monkeypatch.setattr(
        services.start, "__defaults__", (services.DEFAULT_ISSUER, 90.0, docker, _always, _always_docker)
    )
    monkeypatch.chdir(tmp_path)
    assert main(["identity", "start", "--dir", str(where)]) == 1
    err = capsys.readouterr().err
    assert err.startswith(f"catalyst: {services.DOCKER_DOWN}\n") and "docker compose" not in err


# `catalyst identity stop` (REQ-000137-yCNjAMXO; TEST-000285-yCNjAMXO, TEST-000287-yCNjAMXO)


def test_a_stop_runs_compose_stop_in_the_checkout_and_is_logged(tmp_path):
    where = _checkout(tmp_path / "catalyst-users")
    docker = Docker(cwd=where)
    entry = services.stop(where, run=docker)
    assert (["docker", "compose", "stop"], str(where)) in docker.calls
    assert services.runs() == [entry]
    assert entry["how"] == "catalyst identity stop"
    assert entry["command"] == ["docker", "compose", "stop"]
    assert entry["cwd"] == str(where) and entry["config"] == str(where / "compose.yaml")
    assert entry["exit"] == 0 and "error" not in entry
    assert entry["at"].endswith("Z") and entry["user"]


def test_a_stop_and_the_next_start_reuse_the_last_directory(tmp_path):
    where = _checkout(tmp_path / "catalyst-users")
    services.start(where, wait=0, run=Docker(cwd=where), ready=_always)
    stopped = services.stop(None, run=Docker(cwd=where))
    assert stopped["cwd"] == str(where)
    again = services.start(None, wait=0, run=Docker(cwd=where), ready=_always)
    assert again["cwd"] == str(where)
    assert [e["how"] for e in services.runs()] == [
        "catalyst identity start",
        "catalyst identity stop",
        "catalyst identity start",
    ]


def test_a_stop_without_a_checkout_is_refused_before_stopping(tmp_path):
    docker = Docker()
    with pytest.raises(services.ServiceError, match="--dir"):
        services.stop(None, run=docker)
    (tmp_path / "elsewhere").mkdir()
    with pytest.raises(services.ServiceError, match="not a catalyst-users checkout"):
        services.stop(tmp_path / "elsewhere", run=docker)
    assert not any(argv[:2] == ["docker", "compose"] for argv, _ in docker.calls) and services.runs() == []


def test_a_stop_finds_a_checkout_started_by_hand_with_nothing_logged(tmp_path):
    where = _checkout(tmp_path / "catalyst-users")
    docker = Docker(cwd=where, running=True)
    entry = services.stop(None, run=docker)
    assert entry["cwd"] == str(where) and entry["exit"] == 0
    assert (["docker", "compose", "stop"], str(where)) in docker.calls


def test_a_failed_stop_and_a_missing_docker_are_logged_with_their_exit(tmp_path):
    where = _checkout(tmp_path / "catalyst-users")
    failed = services.stop(where, run=Docker(cwd=where, up=1))
    assert failed["exit"] == 1 and "daemon not running" in failed["error"]
    missing = services.stop(where, run=Docker(missing=True))
    assert missing["exit"] == services.MISSING and missing["error"] == "docker is not installed"
    assert [e["exit"] for e in services.runs()] == [1, services.MISSING]


def test_a_start_by_hand_before_catalyst_s_stop_is_logged_first(tmp_path):
    where = _checkout(tmp_path / "catalyst-users")
    services.stop(where, run=Docker(cwd=where, running=True))
    assert [e["how"] for e in services.runs()] == ["observed", "catalyst identity stop"]


def test_the_cli_stops_logs_and_names_the_stop_as_the_last_run(tmp_path, monkeypatch, capsys):
    where = _checkout(tmp_path / "catalyst-users")
    monkeypatch.setattr(subprocess, "run", Docker(cwd=where))
    monkeypatch.setattr(services.shutil, "which", lambda _n: "/usr/bin/docker")
    monkeypatch.setattr(services.stop, "__defaults__", (subprocess.run,))
    monkeypatch.setattr(services.containers, "__defaults__", (subprocess.run,))
    monkeypatch.setattr(services.record_observed, "__defaults__", (subprocess.run,))
    monkeypatch.chdir(tmp_path)
    assert main(["identity", "stop", "--dir", str(where)]) == 0
    assert f"catalyst-users stopped: `docker compose stop` in {where}" in capsys.readouterr().out
    assert main(["identity", "stop"]) == 0  # the last run's checkout
    capsys.readouterr()
    assert main(["identity", "start", "--last"]) == 0
    out = capsys.readouterr().out
    assert "catalyst identity stop" in out and f"in {where}: docker compose stop" in out


def test_the_cli_says_a_failed_stop_and_one_with_nothing_logged(tmp_path, monkeypatch, capsys):
    where = _checkout(tmp_path / "catalyst-users")
    monkeypatch.setattr(subprocess, "run", Docker(cwd=where, up=1))
    monkeypatch.setattr(services.shutil, "which", lambda _n: None)
    monkeypatch.setattr(services.stop, "__defaults__", (subprocess.run,))
    monkeypatch.chdir(tmp_path)
    assert main(["identity", "stop"]) == 1
    assert "--dir" in capsys.readouterr().err
    assert main(["identity", "stop", "--dir", str(where)]) == 1
    err = capsys.readouterr().err
    assert "`docker compose stop`" in err and "failed (1): daemon not running" in err
