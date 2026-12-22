"""V1.2.2 : « -filter_complex_script » supprimé de FFmpeg récent -> lecture/export cassés."""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from cuvio.infrastructure import ffmpeg_tools as tools

ROOT = Path(__file__).resolve().parents[2]


def test_version():
    import cuvio
    assert cuvio.__version__.startswith(("1.2", "1.3", "1.4", "1.5", "1.6", "1.7", "1.8", "1.9", "1.10", "1.11", "1.12", "1.13"))


def test_parse_ffmpeg_major():
    assert tools.parse_ffmpeg_major("ffmpeg version N-130073-g2a475454f8-20261216 Copyright") is None
    assert tools.parse_ffmpeg_major("ffmpeg version n8.1.4-20261203 Copyright") == 8
    assert tools.parse_ffmpeg_major("ffmpeg version 6.1.1 Copyright") == 6
    assert tools.parse_ffmpeg_major("") is None


def _option_for(monkeypatch, version_line: str) -> str:
    class Done:
        stdout = version_line + "\n"
    tools._filter_option_cache.clear()
    monkeypatch.setattr(tools.subprocess, "run", lambda *a, **k: Done())
    return tools.filter_complex_file_option("ffmpeg-test")


def test_option_follows_the_ffmpeg_version(monkeypatch):
    assert _option_for(monkeypatch, "ffmpeg version N-130073-gabc-20261216") == "-/filter_complex"
    assert _option_for(monkeypatch, "ffmpeg version n8.1.4") == "-/filter_complex"
    assert _option_for(monkeypatch, "ffmpeg version 7.0") == "-/filter_complex"
    assert _option_for(monkeypatch, "ffmpeg version 6.1.1") == "-filter_complex_script"
    tools._filter_option_cache.clear()


def test_no_hardcoded_removed_option_in_the_code():
    for path in (ROOT / "src").rglob("*.py"):
        if path.name == "ffmpeg_tools.py":
            continue
        assert '"-filter_complex_script"' not in path.read_text(encoding="utf-8"), path


def test_real_ffmpeg_accepts_the_chosen_option(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg absent")
    tools._filter_option_cache.clear()
    script = tmp_path / "graph.txt"
    script.write_text("color=c=black:s=64x64:d=0.2[v]\n", encoding="utf-8")
    done = subprocess.run(
        [ffmpeg, "-hide_banner", "-v", "error", tools.filter_complex_file_option(ffmpeg),
         str(script), "-map", "[v]", "-f", "null", "-"], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_installer_pins_a_stable_ffmpeg_branch():
    ps1 = (ROOT / "developpement" / "installateur" / "CONSTRUIRE_INSTALLATEUR.ps1"
           ).read_bytes().decode("utf-8-sig")
    assert re.search(r"ffmpeg-n8\.1-latest-win64-gpl-8\.1\.zip", ps1)
    assert "ffmpeg-master-latest" not in ps1
