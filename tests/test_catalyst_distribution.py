"""`catalyst sync --kernel X.Y.Z` / `--module <id>@X.Y.Z`: releases fetched from the distribution (REQ-000139,
TEST-000588), and the `/sync-framework --confirmed` procedure (TEST-000589)."""

import json
import zipfile
from pathlib import Path

import pytest

from catalyst import distribution
from catalyst.__main__ import main
from test_catalyst_init import KERNEL
from test_catalyst_sync import _deployment, _release

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


def _zip(tree: Path, out: Path) -> Path:
    """`tree`'s files at the zip's root, as a release zip holds them."""
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w") as zf:
        for f in sorted(tree.rglob("*")):
            if f.is_file():
                zf.write(f, f.relative_to(tree).as_posix())
    return out


@pytest.fixture
def dist(tmp_path, monkeypatch):
    """A local distribution folder and a fresh catalyst home whose cache it fills."""
    root = tmp_path / "dist" / "catalyst"
    monkeypatch.setenv(distribution.URL_VARIABLE, str(root))
    monkeypatch.setenv("CATALYST_HOME", str(tmp_path / "home"))
    return root


def _publish_kernel(tmp_path: Path, root: Path, version: str) -> Path:
    tree = _release(tmp_path, version)
    return _zip(tree, root / "kernel" / f"v{version}" / f"kernel-v{version}.zip")


def test_a_kernel_version_is_fetched_once_into_the_cache_and_checked(tmp_path, dist):
    _publish_kernel(tmp_path, dist, "1.2.3")
    got = distribution.kernel_zip("1.2.3")
    assert got == distribution.cache_root() / "kernel" / "v1.2.3" / "kernel-v1.2.3.zip"
    (dist / "kernel" / "v1.2.3" / "kernel-v1.2.3.zip").unlink()
    assert distribution.kernel_zip("1.2.3") == got  # the cache is read, not the distribution


def test_a_missing_wrong_or_broken_release_is_refused_and_nothing_stays_cached(tmp_path, dist):
    with pytest.raises(distribution.DistributionError, match=r"has no kernel/v9\.9\.9"):
        distribution.kernel_zip("9.9.9")
    wrong = _publish_kernel(tmp_path, dist, "2.0.0")
    target = dist / "kernel" / "v2.0.1" / "kernel-v2.0.1.zip"
    target.parent.mkdir(parents=True)
    wrong.rename(target)  # a 2.0.0 release published under 2.0.1
    with pytest.raises(distribution.DistributionError, match=r"is kernel 2\.0\.0, not 2\.0\.1"):
        distribution.kernel_zip("2.0.1")
    broken = dist / "kernel" / "v3.0.0" / "kernel-v3.0.0.zip"
    broken.parent.mkdir(parents=True)
    broken.write_text("not a zip", encoding="utf-8")
    with pytest.raises(distribution.DistributionError, match="not a kernel release zip"):
        distribution.kernel_zip("3.0.0")
    assert not list(distribution.cache_root().rglob("*.zip"))
    with pytest.raises(distribution.DistributionError, match="not a kernel version"):
        distribution.kernel_zip("v1.0.0")


def test_a_module_release_is_fetched_by_id_and_version(tmp_path, dist):
    tree = tmp_path / "mod"
    tree.mkdir()
    (tree / "manifest.json").write_text(json.dumps({"id": "demo", "version": "1.0.0"}), encoding="utf-8")
    _zip(tree, dist / "modules" / "demo" / "v1.0.0" / "demo-v1.0.0.zip")
    assert distribution.module_spec("demo@1.0.0") == ("demo", "1.0.0")
    assert distribution.module_spec("../demo") is None and distribution.module_spec("git@host:x.git@v1") is None
    assert distribution.module_zip("demo", "1.0.0").name == "demo-v1.0.0.zip"


def test_an_https_distribution_is_read_through_its_opener(tmp_path, monkeypatch):
    monkeypatch.setenv(distribution.URL_VARIABLE, "https://example.invalid/catalyst")
    monkeypatch.setenv("CATALYST_HOME", str(tmp_path / "home"))
    payload = _zip(_release(tmp_path, "4.5.6"), tmp_path / "k.zip").read_bytes()
    asked = []

    class Response:
        def __init__(self, data):
            self.data = data

        def read(self, n=-1):
            out, self.data = self.data, b""
            return out

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def opener(url, timeout):
        asked.append(url)
        return Response(payload)

    distribution.kernel_zip("4.5.6", opener)
    assert asked == ["https://example.invalid/catalyst/kernel/v4.5.6/kernel-v4.5.6.zip"]


def test_sync_plan_takes_a_version_and_finds_its_base_beside_it(tmp_path, dist, capsys):
    project, deployed = _deployment(tmp_path)
    _publish_kernel(tmp_path, dist, deployed)
    _publish_kernel(tmp_path, dist, "9.9.9")
    assert main(["--project", str(project), "sync", "plan", "--kernel", "9.9.9", "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["to_kernel"] == "9.9.9"
    assert (distribution.cache_root() / "kernel" / f"v{deployed}" / f"kernel-v{deployed}.zip").is_file()
    assert main(["--project", str(project), "sync", "plan", "--kernel", "9.9.8"]) == 1
    assert "has no kernel/v9.9.8" in capsys.readouterr().err


def test_sync_apply_takes_a_version_and_leaves_the_deployment_on_it(tmp_path, dist, capsys):
    """What a headless Upgrade runs (`/sync-framework <version> --confirmed` on a clean plan): `sync apply --kernel
    X.Y.Z` from the distribution, its base fetched beside it, the kernel's change recomposed, nothing left to do."""
    project, deployed = _deployment(tmp_path)
    _publish_kernel(tmp_path, dist, deployed)
    new = _release(tmp_path, "9.9.9")
    rod = new / "rules-of-development.template.md"
    rod.write_text(rod.read_text(encoding="utf-8") + "\n<!-- a change in 9.9.9 -->\n", encoding="utf-8")
    _zip(new, dist / "kernel" / "v9.9.9" / "kernel-v9.9.9.zip")
    assert main(["--project", str(project), "sync", "apply", "--kernel", "9.9.9"]) == 0
    root = project / ".criterion"
    assert (root / "version.txt").read_text(encoding="utf-8").strip() == "9.9.9"
    assert "a change in 9.9.9" in (root / "CODE-OF-CONDUCT.md").read_text(encoding="utf-8")
    capsys.readouterr()
    assert main(["--project", str(project), "sync", "plan", "--kernel", "9.9.9", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["actions"] == []


def test_the_sync_framework_procedure_names_confirmed_and_both_outcomes():
    text = (KERNEL / "rules-of-development.template.md").read_text(encoding="utf-8")
    assert "/sync-framework [latest|<version>] [--confirmed]" in text
    procedure = text[text.index("When the user enters `/sync-framework") :]
    procedure = procedure[: procedure.index("\n\n")]
    assert "`--confirmed`" in procedure and "without asking" in procedure
    assert "stop after the plan, apply nothing" in procedure
    assert "`<kernel>` may be the version `X.Y.Z`" in procedure


def test_a_folder_is_a_folder_on_every_os_a_url_a_url(tmp_path):
    """BUG-000084: a Windows drive letter is no URL scheme."""
    assert distribution.is_local_folder(r"C:\\Users\\me\\cantica-tech\\catalyst")
    assert distribution.is_local_folder("D:/dist/catalyst")
    assert distribution.is_local_folder(str(tmp_path)) and distribution.is_local_folder("~/dist")
    assert distribution.is_local_folder("relative/dist")
    assert not distribution.is_local_folder("https://raw.githubusercontent.com/cantica-tech/cantica-tech/main/catalyst")
    assert not distribution.is_local_folder("file:///tmp/dist")
