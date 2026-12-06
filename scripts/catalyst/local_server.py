"""The local repository server: Forgejo in Docker on this machine (design 35 §3, decision 35.2; REQ-000125
Requirement 3).

`catalyst setup --repository local` starts it so every gate behaves locally as it will in production: real pull
requests, reviews and required checks. Starting is idempotent: a running container is left as it is, a stopped one
is started again, and only a missing one is created. Its data lives in catalyst's home
(`$CATALYST_HOME/services/forgejo/data`), never in a project or a criterion.

Every Docker call goes through `run` (`subprocess.run` by default), so the tests drive it without Docker.
"""

from __future__ import annotations

import shutil
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

#: The container's name: the one catalyst looks for, and creates when it is missing.
CONTAINER = "catalyst-forgejo"
#: The image, an exact release (Forgejo 17.0.2, 2026-11-18): an upgrade is a catalyst change, never a surprise.
IMAGE = "codeberg.org/forgejo/forgejo:17.0.2"
HTTP_PORT = 3000
SSH_PORT = 2222
#: What `catalyst.toml`'s `<side>_provider_api` and the profile's `provider_api` record for it.
API = f"http://localhost:{HTTP_PORT}/api/v1"
DEFAULT_WAIT = 60.0


class LocalServerError(Exception):
    """Docker is missing, or refused to start the server."""


def data_dir() -> Path:
    """Where the server keeps its repositories and settings: `$CATALYST_HOME/services/forgejo/data`."""
    import project_file

    return project_file.home() / "services" / "forgejo" / "data"


def state(run: Callable[..., Any] = subprocess.run) -> str:
    """`running`, `stopped` or `missing`: the container as Docker reports it."""
    if run is subprocess.run and shutil.which("docker") is None:
        raise LocalServerError("docker is not installed: install Docker, or choose `hosted` or `git`")
    out = run(["docker", "inspect", "-f", "{{.State.Running}}", CONTAINER], capture_output=True, text=True, timeout=15)
    if out.returncode != 0:
        return "missing"
    return "running" if out.stdout.strip() == "true" else "stopped"


def plan(run: Callable[..., Any] = subprocess.run) -> str | None:
    """What `ensure` would do, or None when the server already runs."""
    now = state(run)
    if now == "running":
        return None
    if now == "stopped":
        return f"start the stopped container {CONTAINER} ({API})"
    return f"create and start {CONTAINER} from {IMAGE}: http on :{HTTP_PORT}, ssh on :{SSH_PORT}, data in {data_dir()}"


def ready(api: str = API, timeout: float = DEFAULT_WAIT, opener: Callable[..., Any] = urllib.request.urlopen) -> bool:
    """Whether the server's API answers `/version` within `timeout` seconds."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            with opener(f"{api}/version", timeout=5) as resp:
                if resp.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(2)


def ensure(
    run: Callable[..., Any] = subprocess.run, wait: float = DEFAULT_WAIT, opener: Callable[..., Any] | None = None
) -> str:
    """Start the local server unless it already runs; what was done, in one line. Idempotent."""
    now = state(run)
    if now == "running":
        return f"{CONTAINER} already running ({API})"
    if now == "stopped":
        cmd = ["docker", "start", CONTAINER]
        did = f"started the stopped container {CONTAINER}"
    else:
        data_dir().mkdir(parents=True, exist_ok=True)
        cmd = [
            "docker",
            "run",
            "-d",
            "--name",
            CONTAINER,
            "--restart",
            "unless-stopped",
            "-p",
            f"{HTTP_PORT}:3000",
            "-p",
            f"{SSH_PORT}:22",
            "-v",
            f"{data_dir()}:/data",
            # configured, not left at the web installer: SQLite in the data directory, so the API answers at once
            "-e",
            "FORGEJO__security__INSTALL_LOCK=true",
            "-e",
            "FORGEJO__database__DB_TYPE=sqlite3",
            IMAGE,
        ]
        did = f"created and started {CONTAINER} from {IMAGE}"
    out = run(cmd, capture_output=True, text=True, timeout=600)
    if out.returncode != 0:
        raise LocalServerError(f"`{' '.join(cmd[:3])} …` failed: {(out.stderr or out.stdout).strip()}")
    if wait and not ready(API, wait, opener or urllib.request.urlopen):
        return f"{did}; its API ({API}) did not answer within {wait:.0f}s, it may still be starting"
    return f"{did} ({API})"
