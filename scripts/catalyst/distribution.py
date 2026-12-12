"""catalyst's releases as the distribution repository serves them (REQ-000139):
`kernel/vX.Y.Z/kernel-vX.Y.Z.zip` and `modules/<id>/vX.Y.Z/<id>-vX.Y.Z.zip`,
fetched into `$CATALYST_HOME/cache/distribution/` with the same layout, so a
kernel zip finds its sync base beside it (`…/kernel/v<deployed>/…`) as a
downloaded release would.

The distribution is `$CATALYST_DISTRIBUTION_URL` when set — an https URL, a
`file://` URL or a local folder (a distribution checkout's `catalyst/`) — else
catalyst's public distribution repository. A fetched file is written
atomically and reused; one that is not a zip, or whose `manifest.json` names
another version, is refused and removed, so nothing unchecked is ever used.
This writes only catalyst's own cache: never a project or a criterion (L5).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path, PureWindowsPath

DEFAULT_URL = "https://raw.githubusercontent.com/cantica-tech/cantica-tech/main/catalyst"
"""catalyst's public distribution: the folder holding `kernel/` and `modules/`."""

URL_VARIABLE = "CATALYST_DISTRIBUTION_URL"

VERSION = re.compile(r"^\d+\.\d+\.\d+$")
"""A release version as `--kernel` and `--module <id>@` take it: `X.Y.Z`, no `v`."""

MODULE_ID = re.compile(r"^[a-z][a-z0-9-]*$")

TIMEOUT = 60


class DistributionError(Exception):
    """A release could not be fetched, or is not the release asked for."""


def base() -> str:
    """Where releases come from: `$CATALYST_DISTRIBUTION_URL`, else catalyst's public distribution."""
    return (os.environ.get(URL_VARIABLE) or DEFAULT_URL).rstrip("/")


def cache_root() -> Path:
    """The cache the releases are fetched into, under catalyst's home."""
    home = Path(os.environ.get("CATALYST_HOME") or Path.home() / ".catalyst").expanduser()
    return home / "cache" / "distribution"


def is_version(value: str) -> bool:
    """Whether `value` names a release version (`X.Y.Z`) rather than a path."""
    return bool(VERSION.match(value))


def module_spec(value: str) -> tuple[str, str] | None:
    """`<id>@X.Y.Z` as (id, version); None for anything else (a path, a git URL)."""
    module_id, sep, version = value.partition("@")
    if sep and MODULE_ID.match(module_id) and is_version(version):
        return module_id, version
    return None


def _open_url(url: str, timeout: float):
    return urllib.request.urlopen(url, timeout=timeout)  # noqa: S310 — https or file, checked below


def is_local_folder(root: str) -> bool:
    """Whether the distribution `root` is a folder, not a URL: an absolute path (a Windows one too, whose drive letter
    `urlparse` would take for a scheme — BUG-000084), a `~/` path, or text with no scheme."""
    if PureWindowsPath(root).drive or Path(root).expanduser().is_absolute():
        return True
    return urllib.parse.urlparse(root).scheme == ""


def _source(rel: str) -> tuple[str, Path | None]:
    """The release's location, as text, and its local path when the distribution is a folder."""
    root = base()
    if is_local_folder(root):
        local = Path(root).expanduser() / rel
        return str(local), local
    parsed = urllib.parse.urlparse(root)
    if parsed.scheme == "file":
        local = Path(urllib.request.url2pathname(parsed.path)) / rel
        return str(local), local
    if parsed.scheme in ("http", "https"):
        return f"{root}/{rel}", None
    raise DistributionError(f"{URL_VARIABLE} must be an https URL, a file:// URL or a folder, not {root}")


def fetch(rel: str, opener: Callable[..., object] = _open_url) -> Path:
    """The distribution's file at `rel`, in the cache (fetched once, then reused)."""
    dest = cache_root() / rel
    if dest.is_file():
        return dest
    where, local = _source(rel)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".fetch-", dir=dest.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out:
            if local is not None:
                if not local.is_file():
                    raise DistributionError(f"the distribution has no {rel} ({where})")
                with local.open("rb") as src:
                    shutil.copyfileobj(src, out)
            else:
                try:
                    with opener(where, timeout=TIMEOUT) as response:  # type: ignore[attr-defined]
                        shutil.copyfileobj(response, out)
                except urllib.error.HTTPError as exc:
                    raise DistributionError(f"the distribution has no {rel} ({where}: HTTP {exc.code})") from None
                except (urllib.error.URLError, OSError) as exc:
                    raise DistributionError(f"could not fetch {where}: {exc}") from None
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dest


def _checked(path: Path, version: str, what: str) -> Path:
    """`path` when it is a zip whose `manifest.json` names `version`; else it is removed and refused."""
    try:
        with zipfile.ZipFile(path) as zf:
            names = [n for n in zf.namelist() if n.rstrip("/").split("/")[-1] == "manifest.json"]
            manifest = json.loads(zf.read(min(names, key=len))) if names else {}
    except (zipfile.BadZipFile, KeyError, ValueError, OSError):
        path.unlink(missing_ok=True)
        raise DistributionError(f"{path.name} from the distribution is not a {what} release zip") from None
    found = str(manifest.get("version", ""))
    if found != version:
        path.unlink(missing_ok=True)
        raise DistributionError(f"{path.name} from the distribution is {what} {found or '(no version)'}, not {version}")
    return path


def kernel_zip(version: str, opener: Callable[..., object] = _open_url) -> Path:
    """The kernel release `version` (`kernel-vX.Y.Z.zip`), fetched and checked."""
    if not is_version(version):
        raise DistributionError(f"not a kernel version: {version}")
    return _checked(fetch(f"kernel/v{version}/kernel-v{version}.zip", opener), version, "kernel")


def module_zip(module_id: str, version: str, opener: Callable[..., object] = _open_url) -> Path:
    """The module release `<id>-vX.Y.Z.zip`, fetched and checked."""
    if not MODULE_ID.match(module_id) or not is_version(version):
        raise DistributionError(f"not a module release: {module_id}@{version}")
    rel = f"modules/{module_id}/v{version}/{module_id}-v{version}.zip"
    return _checked(fetch(rel, opener), version, f"{module_id} module")
