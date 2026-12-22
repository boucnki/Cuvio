"""V1.0.0 : exécutable + installateur, clés hors du public."""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INST = ROOT / "developpement" / "installateur"


def test_version():
    import cuvio
    assert cuvio.__version__.startswith(("1.0", "1.1", "1.2", "1.3", "1.4", "1.5", "1.6", "1.7", "1.8", "1.9", "1.10", "1.11", "1.12", "1.13"))


def test_launcher_is_a_gui_pe_with_icon_and_sources():
    data = (INST / "Cuvio.exe").read_bytes()
    assert data[:2] == b"MZ"
    pe = int.from_bytes(data[0x3C:0x40], "little")
    assert data[pe:pe + 4] == b"PE\0\0"
    subsystem = int.from_bytes(data[pe + 24 + 68:pe + 24 + 70], "little")
    assert subsystem == 2  # fenêtre, pas de console qui clignote
    assert b"pythonw.exe" in (INST / "launcher.c").read_bytes()
    assert "cuvio.ico" in (INST / "launcher.rc").read_text()


def test_inno_script_is_per_user_with_shortcuts():
    iss = (INST / "cuvio.iss").read_text(encoding="utf-8")
    assert "PrivilegesRequired=lowest" in iss
    assert "{autoprograms}" in iss and "{autodesktop}" in iss
    assert "Cuvio-Setup-" in iss
    assert "cuvio.firstrun" in iss


def test_build_script_bundles_python_ffmpeg_and_strips_keys():
    ps1 = (INST / "CONSTRUIRE_INSTALLATEUR.ps1").read_bytes().decode("utf-8-sig")
    for needle in ("embed-amd64", "../src", "ffprobe.exe", "default_keys.json", "ISCC.exe",
                   "onnxruntime-directml", "AvecCles"):
        assert needle in ps1
    assert (ROOT / "CONSTRUIRE_INSTALLATEUR.bat").is_file()


def test_no_secret_key_in_source():
    for path in (ROOT / "src").rglob("*.py"):
        text = path.read_text(encoding="utf-8", errors="ignore")
        assert not re.search(r"\b\d{8}-[0-9a-f]{25}\b", text), path


def test_default_keys_come_from_json_and_installer_can_run_without():
    from cuvio.claude_connector import web_visuals
    data = json.loads((ROOT / "resources" / "default_keys.json").read_text())
    assert set(data) >= {"pixabay", "freesound"}
    assert set(web_visuals.DEFAULT_KEYS) == {k for k, v in data.items() if v}


def test_firstrun_is_idempotent_and_silent(tmp_path, monkeypatch):
    from cuvio import firstrun
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("CUVIO_INSTALLED", raising=False)
    assert firstrun.needs_firstrun()
    assert firstrun.start_in_background() is None  # pas la version installée
    monkeypatch.setenv("CUVIO_SKIP_MODEL_DOWNLOAD", "1")
    assert not firstrun.needs_firstrun()


def test_firstrun_writes_marker_when_all_steps_succeed(tmp_path, monkeypatch):
    from cuvio import firstrun
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    for name in ("download_transcription_model", "download_translation_models", "install_gpu_libraries"):
        monkeypatch.setattr(firstrun, name, lambda: True)
    assert all(firstrun.run_all().values())
    assert not firstrun.needs_firstrun()


def test_firstrun_failure_keeps_retrying_next_launch(tmp_path, monkeypatch):
    from cuvio import firstrun
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(firstrun, "download_transcription_model", lambda: False)
    monkeypatch.setattr(firstrun, "download_translation_models", lambda: True)
    monkeypatch.setattr(firstrun, "install_gpu_libraries", lambda: True)
    assert not all(firstrun.run_all().values())
    assert firstrun.needs_firstrun()
