"""V0.19.0.1 : le sélecteur d'import acceptait mal les .aif / .aiff (et d'autres formats)."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from cuvio.claude_connector import editing, studio
from cuvio.infrastructure.ffmpeg_tools import FFmpegTools
from cuvio.infrastructure.ffprobe_service import FFprobeService
from cuvio.ui import main_window


def _patterns(label: str) -> set[str]:
    match = re.search(rf"{label} \(([^)]*)\)", main_window.IMPORT_FILTER)
    assert match, label
    return set(match.group(1).split())


@pytest.mark.parametrize("suffix", ["aif", "aiff", "wav", "mp3", "m4a", "flac", "opus", "wma"])
def test_le_selecteur_d_import_liste_tous_les_sons(suffix) -> None:
    assert f"*.{suffix}" in _patterns("Médias")
    assert f"*.{suffix}" in _patterns("Sons")


def test_le_selecteur_garde_les_videos_et_images() -> None:
    medias = _patterns("Médias")
    for pattern in ("*.mp4", "*.mov", "*.mkv", "*.mts", "*.ts", "*.mpg", "*.wmv", "*.png", "*.webp"):
        assert pattern in medias
    assert "Tous les fichiers (*.*)" in main_window.IMPORT_FILTER


def test_claude_et_le_studio_connaissent_les_aif() -> None:
    assert ".aif" in editing.MEDIA_SUFFIXES and ".aiff" in editing.MEDIA_SUFFIXES
    assert ".aif" in studio.AUDIO_SUFFIXES and ".aiff" in studio.AUDIO_SUFFIXES


def test_un_aif_24_bits_big_endian_s_importe_et_se_decode(tmp_path: Path) -> None:
    tools = FFmpegTools.locate()
    if not tools.ffmpeg:
        pytest.skip("FFmpeg absent")
    path = tmp_path / "Miserable Girl Final Mix.aif"
    subprocess.run([tools.ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i",
                    "sine=frequency=440:duration=2", "-ar", "44100", "-c:a", "pcm_s24be",
                    str(path)], check=True)
    media = FFprobeService(tools).probe(path)
    assert media.media_kind == "audio" and media.has_audio and not media.has_video
    assert media.audio_codec == "pcm_s24be"
    assert abs(media.duration_us - 2_000_000) < 20_000

    from cuvio.services.multicam import decode_audio

    samples = decode_audio(tools.ffmpeg, str(path), 8000)
    assert len(samples) == 16000
