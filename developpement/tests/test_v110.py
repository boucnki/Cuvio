"""V1.1.0 : mises à jour légères, icône de la barre des tâches, plus de crash à la fermeture."""
from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path

import pytest

from cuvio import updater

ROOT = Path(__file__).resolve().parents[2]
INST = ROOT / "developpement" / "installateur"


def test_version():
    import cuvio
    assert cuvio.__version__.startswith(("1.1", "1.2", "1.3", "1.4", "1.5", "1.6", "1.7", "1.8", "1.9", "1.10", "1.11", "1.12", "1.13"))


def test_every_temporary_directory_tolerates_locked_files():
    """Crash V1.0.0 : ffmpeg tenait encore test_h264.mp4 à la fermeture (WinError 32)."""
    for path in (ROOT / "src").rglob("*.py"):
        text = path.read_text(encoding="utf-8", errors="ignore")
        for match in re.finditer(r"TemporaryDirectory\(([^\n]*)", text):
            assert "ignore_cleanup_errors=True" in match.group(1), (path, match.group(0))


def test_version_comparison():
    assert updater.is_newer("1.1.0", "1.0.0")
    assert updater.is_newer("v1.0.1", "1.0.0")
    assert updater.is_newer("2.0", "1.9.9")
    assert not updater.is_newer("1.0.0", "1.0.0")
    assert not updater.is_newer("1.0", "1.0.0")
    assert not updater.is_newer("0.24.0", "1.0.0")


def test_parse_release_picks_the_assets():
    release = {"tag_name": "v1.2.0", "body": "Nouveautés", "html_url": "https://x/y",
               "assets": [
                   {"name": "Cuvio-Setup-1.2.0.exe", "browser_download_url": "https://x/setup"},
                   {"name": "Cuvio-Update-1.2.0.zip", "browser_download_url": "https://x/up"},
                   {"name": "Cuvio-Update-1.2.0.zip.sha256", "browser_download_url": "https://x/sha"}]}
    info = updater.parse_release(release)
    assert info["version"] == "1.2.0"
    assert info["update_url"] == "https://x/up" and info["sha_url"] == "https://x/sha"
    assert info["setup_url"] == "https://x/setup"
    assert updater.parse_release({**release, "draft": True}) is None
    assert updater.parse_release({**release, "prerelease": True}) is None
    assert updater.parse_release({"tag_name": "nightly"}) is None


def _package(path: Path, files: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return path


def _installed(root: Path) -> None:
    (root / "src" / "cuvio").mkdir(parents=True)
    (root / "src" / "cuvio" / "x.py").write_text("old")
    (root / "resources").mkdir()
    (root / "resources" / "r.txt").write_text("old")
    (root / "runtime").mkdir()
    (root / "runtime" / "python.exe").write_text("moteur")
    (root / "tools").mkdir()
    (root / "tools" / "ffmpeg.exe").write_text("ffmpeg")
    (root / "run_cuvio.py").write_text("old")


def test_apply_replaces_code_and_keeps_engine(tmp_path):
    _installed(tmp_path)
    package = _package(tmp_path / "up.zip", {
        "src/cuvio/x.py": "new", "src/cuvio/y.py": "new", "resources/r.txt": "new",
        "run_cuvio.py": "new", "manifest.json": json.dumps({"version": "1.2.0"})})
    updater.apply_package(package, tmp_path)
    assert (tmp_path / "src" / "cuvio" / "x.py").read_text() == "new"
    assert (tmp_path / "src" / "cuvio" / "y.py").exists()
    assert (tmp_path / "run_cuvio.py").read_text() == "new"
    assert (tmp_path / "runtime" / "python.exe").read_text() == "moteur"
    assert (tmp_path / "tools" / "ffmpeg.exe").read_text() == "ffmpeg"
    assert not list(tmp_path.glob("*.old")) and not (tmp_path / "update-staging").exists()


def test_apply_ignores_dangerous_paths(tmp_path):
    _installed(tmp_path)
    package = _package(tmp_path / "up.zip", {
        "src/cuvio/x.py": "new", "../evil.txt": "x", "runtime/python.exe": "piege",
        "tools/ffmpeg.exe": "piege"})
    updater.apply_package(package, tmp_path)
    assert not (tmp_path.parent / "evil.txt").exists()
    assert (tmp_path / "runtime" / "python.exe").read_text() == "moteur"
    assert (tmp_path / "tools" / "ffmpeg.exe").read_text() == "ffmpeg"


def test_apply_without_code_is_refused_and_nothing_changes(tmp_path):
    _installed(tmp_path)
    package = _package(tmp_path / "up.zip", {"README.md": "seul"})
    with pytest.raises(RuntimeError):
        updater.apply_package(package, tmp_path)
    assert (tmp_path / "src" / "cuvio" / "x.py").read_text() == "old"


def test_apply_rolls_back_when_a_step_fails(tmp_path, monkeypatch):
    _installed(tmp_path)
    package = _package(tmp_path / "up.zip", {"src/cuvio/x.py": "new", "resources/r.txt": "new"})
    real_rename = Path.rename
    calls = {"n": 0}

    def flaky(self, target):
        calls["n"] += 1
        if self.name == "resources" and self.parent == tmp_path / "update-staging":
            raise OSError("fichier verrouillé")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", flaky)
    with pytest.raises(OSError):
        updater.apply_package(package, tmp_path)
    monkeypatch.undo()
    assert (tmp_path / "src" / "cuvio" / "x.py").read_text() == "old"
    assert (tmp_path / "resources" / "r.txt").read_text() == "old"


def test_engine_compatibility(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "app_dir", lambda: tmp_path)
    assert updater.engine_compatible({})
    assert updater.engine_compatible({"runtime_stamp": "abc"})  # installation V1.0.0 sans empreinte
    (tmp_path / "runtime-stamp.txt").write_text("abc\n")
    assert updater.engine_compatible({"runtime_stamp": "abc"})
    assert not updater.engine_compatible({"runtime_stamp": "autre"})


def test_checksum(tmp_path):
    f = tmp_path / "a.bin"
    f.write_bytes(b"cuvio")
    import hashlib
    assert updater.sha256_of(f) == hashlib.sha256(b"cuvio").hexdigest()


def test_update_repo_is_configured():
    assert "/" in updater.update_repo()


def test_helper_script_is_standard_library_only():
    text = (ROOT / "src" / "cuvio" / "apply_update.py").read_text(encoding="utf-8")
    imports = set(re.findall(r"^(?:import|from)\s+(\w+)", text, re.M))
    assert "cuvio" not in imports and "PySide6" not in imports


def test_menu_and_startup_hooks(qapp=None):
    text = (ROOT / "src" / "cuvio" / "ui" / "main_window.py").read_text(encoding="utf-8")
    assert "help.updates" in text and "check_updates_on_startup" in text
    assert "check_updates_on_startup" in (ROOT / "src" / "cuvio" / "app.py").read_text(encoding="utf-8")


def test_taskbar_icon_setup():
    iss = (INST / "cuvio.iss").read_text(encoding="utf-8")
    assert iss.count('AppUserModelID: "Cuvio.VideoEditor"') == 2
    app = (ROOT / "src" / "cuvio" / "app.py").read_text(encoding="utf-8")
    assert "Cuvio.VideoEditor" in app and "window.setWindowIcon" in app


def test_build_script_makes_the_update_package():
    ps1 = (INST / "CONSTRUIRE_INSTALLATEUR.ps1").read_bytes().decode("utf-8-sig")
    for needle in ("Cuvio-Update-", "runtime-stamp.txt", "manifest.json", ".sha256"):
        assert needle in ps1
