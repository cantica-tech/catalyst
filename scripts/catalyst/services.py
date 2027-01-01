"""catalyst-users started and stopped on this machine, and every run logged (fw-IDENTITY-000018, REQ-000130,
REQ-000137, REQ-000154).

`catalyst identity start` runs catalyst-users' `docker compose up -d` in its checkout, waits for its realm to answer
and appends the run to `$CATALYST_HOME/services/catalyst-users/logs/runs.log`: one JSON object per line, the last
line the latest run. `catalyst identity stop` runs `docker compose stop` there (the containers are kept, so the next
start resumes them) and appends the stop the same way. When Docker does not answer, a start opens Docker Desktop and
waits for it first, where Docker Desktop is the Docker this machine uses. A start made outside catalyst (the same command typed by hand) is found from Docker's own
record of the container (its compose working directory and start time) the next time catalyst looks at the provider,
and appended as observed: its command is then unknown and written as null, never guessed.
"""

from __future__ import annotations

import getpass
import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SERVICE = "catalyst-users"
DEFAULT_ISSUER = "http://localhost:8080/realms/catalyst"  # what catalyst-users' compose.yaml serves
COMMAND = ("docker", "compose", "up", "-d")
STOP_COMMAND = ("docker", "compose", "stop")  # not `down`: the containers stay, for the next `up -d` to resume
DEFAULT_WAIT = 90.0
DOCKER_WAIT = 90.0  # how long a start waits for Docker once it opened Docker Desktop
DOCKER_DOWN = "Docker isn't running: start Docker Desktop, then try again"
MISSING = 127  # the shell's "command not found", recorded when docker is not installed


class ServiceError(Exception):
    """A start or stop catalyst refuses before running anything (no checkout to run it in)."""


def log_path() -> Path:
    """The runs log: `$CATALYST_HOME/services/catalyst-users/logs/runs.log`, in catalyst's home, never a criterion."""
    import project_file

    return project_file.home() / "services" / SERVICE / "logs" / "runs.log"


def runs() -> list[dict[str, Any]]:
    """Every logged run, start or stop, oldest first; a line that is not a JSON object is skipped."""
    path = log_path()
    if not path.is_file():
        return []
    found: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(entry, dict):
            found.append(entry)
    return found


def last_run() -> dict[str, Any] | None:
    """The latest logged run, a start or a stop, or None when nothing is logged."""
    logged = runs()
    return logged[-1] if logged else None


def record(entry: dict[str, Any]) -> dict[str, Any]:
    """Append one run to the runs log (created with its directories) and return it."""
    path = log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def is_checkout(directory: Path) -> bool:
    """Whether `directory` is a catalyst-users checkout's root: its `compose.yaml` beside the realm it imports."""
    return (directory / "compose.yaml").is_file() and (directory / "keycloak" / "realm-catalyst.json").is_file()


def checkout(directory: str | Path | None) -> Path:
    """The checkout to start or stop from: `directory`, else the last logged run's. Raises ServiceError when there is
    neither, or when it is not a catalyst-users checkout."""
    if directory is None:
        last = last_run()
        if not last or not last.get("cwd"):
            raise ServiceError(
                f"no catalyst-users start is logged in {log_path()}: pass --dir <your catalyst-users checkout>"
            )
        directory = last["cwd"]
    path = Path(directory).expanduser().resolve()
    if not is_checkout(path):
        raise ServiceError(
            f"{path} is not a catalyst-users checkout (no compose.yaml beside keycloak/realm-catalyst.json): "
            "pass --dir <your catalyst-users checkout>"
        )
    return path


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _user() -> str:
    try:
        return getpass.getuser()
    except (KeyError, OSError):
        return ""


def containers(run: Callable[..., Any] = subprocess.run) -> list[dict[str, Any]]:
    """catalyst-users' running containers, from Docker: each `cwd` (its compose working directory), `config` (its
    compose file) and `started_at`. Empty when Docker is missing, down or slow to answer."""
    if shutil.which("docker") is None and run is subprocess.run:
        return []
    try:
        ids = run(
            ["docker", "ps", "-q", "--filter", "label=com.docker.compose.service"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if ids.returncode != 0 or not ids.stdout.split():
            return []
        out = run(["docker", "inspect", *ids.stdout.split()], capture_output=True, text=True, timeout=5)
        described = json.loads(out.stdout) if out.returncode == 0 else []
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return []
    found = []
    for c in described:
        labels = (c.get("Config") or {}).get("Labels") or {}
        cwd = labels.get("com.docker.compose.project.working_dir")
        if not cwd or not is_checkout(Path(cwd)):
            continue
        found.append(
            {
                "cwd": cwd,
                "config": labels.get("com.docker.compose.project.config_files"),
                "started_at": (c.get("State") or {}).get("StartedAt"),
            }
        )
    return found


def record_observed(run: Callable[..., Any] = subprocess.run) -> list[dict[str, Any]]:
    """Log every start Docker shows that the log does not hold yet (made outside catalyst): `how: observed`, its
    command null (catalyst did not see it). Returns what it appended."""
    known = {e.get("started_at") for e in runs() if e.get("started_at")}
    added = []
    for c in containers(run):
        if not c["started_at"] or c["started_at"] in known:
            continue
        known.add(c["started_at"])
        added.append(
            record(
                {
                    "at": _now(),
                    "how": "observed",
                    "user": None,
                    "cwd": c["cwd"],
                    "config": c["config"],
                    "command": None,
                    "exit": None,
                    "started_at": c["started_at"],
                    "ready": None,
                }
            )
        )
    return added


def realm_ready(
    issuer: str,
    wait: float,
    opener: Callable[..., Any] = urllib.request.urlopen,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> bool:
    """Whether `issuer` answers 200 within `wait` seconds, asked every two seconds."""
    deadline = clock() + wait
    while True:
        try:
            with opener(issuer, timeout=5) as response:
                if getattr(response, "status", 200) == 200:
                    return True
        except (urllib.error.URLError, OSError, ValueError):
            pass
        if clock() >= deadline:
            return False
        sleep(2.0)


def docker_answers(run: Callable[..., Any] = subprocess.run) -> bool:
    """Whether the Docker daemon answers. One that is starting can hold the question: no answer in 5 s is a no.
    Raises FileNotFoundError when docker is not installed."""
    try:
        asked = run(["docker", "version", "--format", "{{.Server.Version}}"], capture_output=True, text=True, timeout=5)
    except subprocess.TimeoutExpired:
        return False
    return asked.returncode == 0


def open_docker_desktop(run: Callable[..., Any] = subprocess.run) -> bool:
    """Ask Docker Desktop to start, without waiting for it: whether it was asked. Not asked when this machine's docker
    is another one (`DOCKER_HOST`, or a context that is neither Docker Desktop's nor the default): opening Docker
    Desktop would not make that one answer. False too when Docker Desktop is not installed or refuses."""
    if os.environ.get("DOCKER_HOST"):
        return False
    try:
        context = run(["docker", "context", "show"], capture_output=True, text=True, timeout=5)
        name = context.stdout.strip()
        if context.returncode != 0 or not (name == "default" or name.startswith("desktop-")):
            return False
        asked = run(["docker", "desktop", "start", "--detach"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return asked.returncode == 0


def wait_for_docker(
    run: Callable[..., Any] = subprocess.run,
    wait: float = DOCKER_WAIT,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> bool:
    """Whether Docker answers within `wait` seconds, asked every two seconds."""
    deadline = clock() + wait
    while not docker_answers(run):
        if clock() >= deadline:
            return False
        sleep(2.0)
    return True


def start(
    directory: str | Path | None,
    issuer: str = DEFAULT_ISSUER,
    wait: float = DEFAULT_WAIT,
    run: Callable[..., Any] = subprocess.run,
    ready: Callable[[str, float], bool] = realm_ready,
    docker_ready: Callable[[Callable[..., Any]], bool] = wait_for_docker,
) -> dict[str, Any]:
    """Start catalyst-users from its checkout (`checkout`), wait for its realm unless `wait` is 0, and log the run,
    whether it succeeded or not. When Docker does not answer, Docker Desktop is opened and waited for first
    (`opened_docker` in the entry); when it still does not, nothing is run and `exit` stays null. Returns the logged entry; raises ServiceError before running anything when there is
    no checkout."""
    where = checkout(directory)
    record_observed(run)  # a start made by hand since the last look is logged before this one
    entry: dict[str, Any] = {
        "at": _now(),
        "how": "catalyst identity start",
        "user": _user(),
        "cwd": str(where),
        "config": str(where / "compose.yaml"),
        "command": list(COMMAND),
        "exit": None,
        "started_at": None,
        "ready": None,
    }
    try:
        if not docker_answers(run):
            opened = open_docker_desktop(run)
            if opened:
                entry["opened_docker"] = True
            if not opened or not docker_ready(run):
                entry["error"] = DOCKER_DOWN
                return record(entry)
        done = run(list(COMMAND), cwd=str(where), capture_output=True, text=True)
        entry["exit"] = done.returncode
        if done.returncode != 0:
            entry["error"] = (done.stderr or done.stdout or "").strip()[-2000:]
    except FileNotFoundError:
        entry["exit"] = MISSING
        entry["error"] = "docker is not installed"
    if entry["exit"] == 0:
        mine = [c for c in containers(run) if c["cwd"] == str(where)]
        entry["started_at"] = mine[0]["started_at"] if mine else None
        if wait > 0:
            entry["ready"] = ready(issuer, wait)
    return record(entry)


def stop(directory: str | Path | None, run: Callable[..., Any] = subprocess.run) -> dict[str, Any]:
    """Stop catalyst-users in its checkout (`checkout`) with `docker compose stop` and log the run, whether it
    succeeded or not (REQ-000137). Returns the logged entry; raises ServiceError before running the stop when there
    is no checkout, neither given, logged, nor running (seen by Docker)."""
    record_observed(run)  # a start made by hand is logged first: its checkout is then the one to stop
    where = checkout(directory)
    entry: dict[str, Any] = {
        "at": _now(),
        "how": "catalyst identity stop",
        "user": _user(),
        "cwd": str(where),
        "config": str(where / "compose.yaml"),
        "command": list(STOP_COMMAND),
        "exit": None,
    }
    try:
        done = run(list(STOP_COMMAND), cwd=str(where), capture_output=True, text=True)
        entry["exit"] = done.returncode
        if done.returncode != 0:
            entry["error"] = (done.stderr or done.stdout or "").strip()[-2000:]
    except FileNotFoundError:
        entry["exit"] = MISSING
        entry["error"] = "docker is not installed"
    return record(entry)
