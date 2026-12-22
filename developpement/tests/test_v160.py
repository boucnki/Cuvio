"""V1.6.0 : toujours la carte graphique la plus performante."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

from cuvio.services import gpu_preference as gp

ROOT = Path(__file__).resolve().parents[2]
LAPTOP = ["Intel(R) UHD Graphics | 31.0.101.2140",
          "NVIDIA GeForce GTX 1650 with Max-Q Design | 32.0.15.7602"]


def test_version():
    import cuvio
    assert cuvio.__version__.startswith(("1.6", "1.7", "1.8", "1.9", "1.10", "1.11", "1.12", "1.13"))


class _Registry:
    def __init__(self, values=None):
        self.values = dict(values or {})

    def get(self, name):
        return self.values.get(name)

    def set(self, name, value):
        self.values[name] = value


def test_programs_are_set_to_high_performance_without_overriding_the_user(tmp_path):
    ffmpeg, python, chosen = tmp_path / "ffmpeg.exe", tmp_path / "pythonw.exe", tmp_path / "x.exe"
    registry = _Registry({str(chosen): "GpuPreference=1;"})          # choix fait à la main
    report = gp.ensure_high_performance([ffmpeg, python, chosen], registry=registry)
    assert registry.values[str(ffmpeg)] == "GpuPreference=2;"
    assert registry.values[str(python)] == "GpuPreference=2;"
    assert registry.values[str(chosen)] == "GpuPreference=1;"
    assert report[str(chosen)] == "choix de l'utilisateur gardé"
    again = gp.ensure_high_performance([ffmpeg], registry=registry)
    assert again[str(ffmpeg)] == "déjà"


def test_preference_can_be_disabled(monkeypatch, tmp_path):
    monkeypatch.setenv("CUVIO_GPU_PREFERENCE", "0")
    registry = _Registry()
    assert gp.ensure_high_performance([tmp_path / "a.exe"], registry=registry) == {}
    assert registry.values == {}


def test_the_strongest_card_is_tried_first():
    assert gp.scale_backend_order(LAPTOP) == ("cuda", "d3d11", "qsv")
    assert gp.scale_backend_order(["Intel(R) Iris Xe", "AMD Radeon RX 6600M"])[:2] == ("cuda", "d3d11")
    assert gp.scale_backend_order(["Intel(R) UHD Graphics"]) == ("cuda", "qsv", "d3d11")
    assert gp.encoder_order("h264") == ("h264_nvenc", "h264_amf", "h264_qsv")
    from cuvio.engines.export_presets import _HW_CANDIDATES

    assert _HW_CANDIDATES["h264"] == ("h264_nvenc", "h264_amf", "h264_qsv")


def test_nvidia_decoding_is_requested_when_it_works():
    from cuvio.services import hardware_profile as hp

    previous = hp.cached_profile()
    try:
        hp.set_profile_for_tests(None)
        assert hp.decode_hwaccel_arguments() == ["-hwaccel", "auto"]
        hp.set_profile_for_tests(hp.HardwareProfile(details={"cuda": "oui"}))
        # V1.7.0 : CUDA seulement pour un format que la carte sait lire.
        assert hp.decode_hwaccel_arguments("h264") == ["-hwaccel", "cuda"]
        assert hp.decode_hwaccel_arguments() == ["-hwaccel", "auto"]
        hp.set_profile_for_tests(hp.HardwareProfile(details={"cuda": "Cannot load nvcuda.dll"}))
        assert hp.decode_hwaccel_arguments("h264") == ["-hwaccel", "auto"]
    finally:
        hp.set_profile_for_tests(previous)


def test_no_tool_asks_ffmpeg_to_pick_a_card_by_itself():
    offenders = [path.name for path in (ROOT / "src").rglob("*.py")
                 if '["-hwaccel", "auto"]' in path.read_text(encoding="utf-8")
                 and path.name != "hardware_profile.py"]
    assert offenders == []


def test_directml_asks_for_the_high_performance_card():
    providers = gp.directml_providers()
    assert providers[0] == ("DmlExecutionProvider", {"performance_preference": "high_performance"})
    assert providers[-1] == "CPUExecutionProvider"
    source = (ROOT / "src" / "cuvio" / "services" / "segmentation_models.py").read_text(encoding="utf-8")
    assert source.count("session = _dml_session(ort, path, options)") == 2


def test_profile_explains_why_nvidia_does_not_encode(monkeypatch):
    from cuvio.engines import export_presets as ep
    from cuvio.services import hardware_profile as hp

    monkeypatch.setattr(ep, "probe_encoders", lambda _ffmpeg: {"h264_hw": "h264_qsv",
                                                                "hevc_hw": "hevc_qsv"})
    monkeypatch.setitem(ep._ENCODER_FAILURES, "h264_nvenc",
                        "Driver does not support the required nvenc API version")
    monkeypatch.setattr(hp, "_sample_clip", lambda *_a, **_k: None)
    profile = hp.probe_profile("ffmpeg", gpus=LAPTOP)
    assert "nvenc API" in profile.details["nvenc"]
    assert hp.PROFILE_VERSION >= 2                    # ancien profil refait au lancement


# -- FFmpeg livré par la mise à jour ------------------------------------------------------

def test_release_ffmpeg_pack_is_found():
    from cuvio import updater

    info = updater.parse_release({"tag_name": "v1.6.0", "assets": [
        {"name": "Cuvio-Update-1.6.0.zip", "browser_download_url": "https://x/u"},
        {"name": "Cuvio-FFmpeg-1.6.0.zip", "browser_download_url": "https://x/f"},
        {"name": "Cuvio-FFmpeg-1.6.0.zip.sha256", "browser_download_url": "https://x/fs"}]})
    assert info["ffmpeg_url"] == "https://x/f" and info["ffmpeg_sha_url"] == "https://x/fs"


def test_ffmpeg_is_downloaded_only_when_it_changed(tmp_path, monkeypatch):
    from cuvio import updater

    monkeypatch.setattr(updater, "app_dir", lambda: tmp_path)
    assert not updater.ffmpeg_needed({})
    assert updater.ffmpeg_needed({"ffmpeg_stamp": "ffmpeg version n8.1.4"})    # rien d'inscrit
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "ffmpeg-stamp.txt").write_text("ffmpeg version n8.1.4\r\n")
    assert not updater.ffmpeg_needed({"ffmpeg_stamp": "ffmpeg version n8.1.4"})
    assert updater.ffmpeg_needed({"ffmpeg_stamp": "ffmpeg version n8.1.5"})


def test_ffmpeg_pack_replaces_the_tools_folder(tmp_path):
    from cuvio.apply_update import apply_tools

    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "ffmpeg.exe").write_text("master")
    pack = tmp_path / "pack.zip"
    with zipfile.ZipFile(pack, "w") as archive:
        archive.writestr("tools/ffmpeg.exe", "n8.1")
        archive.writestr("tools/ffprobe.exe", "n8.1")
        archive.writestr("tools/ffmpeg-stamp.txt", "ffmpeg version n8.1.4")
        archive.writestr("../evil.exe", "x")
    apply_tools(pack, tmp_path)
    assert (tmp_path / "tools" / "ffmpeg.exe").read_text() == "n8.1"
    assert (tmp_path / "tools" / "ffprobe.exe").is_file()
    assert not (tmp_path.parent / "evil.exe").exists() and not (tmp_path / "tools.old").exists()


def test_incomplete_ffmpeg_pack_leaves_ffmpeg_alone(tmp_path):
    import pytest

    from cuvio.apply_update import apply_tools

    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "ffmpeg.exe").write_text("master")
    pack = tmp_path / "pack.zip"
    with zipfile.ZipFile(pack, "w") as archive:
        archive.writestr("tools/readme.txt", "x")
    with pytest.raises(RuntimeError):
        apply_tools(pack, tmp_path)
    assert (tmp_path / "tools" / "ffmpeg.exe").read_text() == "master"


def test_build_script_publishes_the_ffmpeg_pack():
    ps1 = (ROOT / "developpement" / "installateur" / "CONSTRUIRE_INSTALLATEUR.ps1"
           ).read_bytes().decode("utf-8-sig")
    for needle in ("ffmpeg-stamp.txt", "Cuvio-FFmpeg-", "ffmpeg_stamp = $ffStamp"):
        assert needle in ps1


def test_startup_registers_the_preference():
    app = (ROOT / "src" / "cuvio" / "app.py").read_text(encoding="utf-8")
    assert "ensure_high_performance()" in app and '"gpu_preference"' in app
    json.dumps(gp.ensure_high_performance([], registry=_Registry()))
