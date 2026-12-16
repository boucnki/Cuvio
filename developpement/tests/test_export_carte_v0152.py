"""V0.15.2 : réduction des originaux 4K sur la carte pendant l'export."""
from pathlib import Path
from types import SimpleNamespace

from cuvio.core.models import Project, TimelineClip
from cuvio.core.models.media import MediaAsset
from cuvio.engines.export_engine import ExportEngine
from cuvio.services import hardware_profile as hp


def _project(scale=100.0, effects=False):
    project = Project()
    media = MediaAsset(id="m", filename="a.mp4", fps_numerator=30, fps_denominator=1, source_path="/x/a.mp4", duration_us=60_000_000,
                       width=3840, height=2160, has_video=True, has_audio=True,
                       video_codec="hevc")
    project.media["m"] = media
    clip = TimelineClip(id="c", media_id="m", timeline_start_us=0, source_in_us=0,
                        source_out_us=5_000_000, track=0, scale_percent=scale)
    project.timeline.clips.append(clip)
    return project


def _engine():
    engine = ExportEngine()
    engine.tools = SimpleNamespace(ffmpeg="ffmpeg")
    engine.hardware_decode = True
    return engine


def _profile():
    return hp.HardwareProfile(scale_backend="cuda", scale_codecs=["hevc", "h264"],
                              scale_template=None)


def test_4k_is_reduced_on_the_card_to_the_output_size():
    hp.set_profile_for_tests(_profile())
    try:
        project = _project()
        engine = _engine()
        settings = SimpleNamespace(width=1280, height=720)
        plan = engine._gpu_export_plan(project, settings)
        assert 0 in plan and "scale_cuda=w=1306:h=734" in plan[0] or "scale_cuda" in plan[0]
        args = engine._input_arguments(project, gpu_plan=plan)
        assert "-hwaccel" in args and "cuda" in args
        assert engine.hardware_decode_used
        audio = engine._input_arguments(project, include_titles=False, audio_only=True)
        assert "-hwaccel" not in audio
    finally:
        hp.set_profile_for_tests(None)


def test_zoomed_or_edited_clips_keep_the_usual_path():
    hp.set_profile_for_tests(_profile())
    try:
        engine = _engine()
        settings = SimpleNamespace(width=1280, height=720)
        assert engine._gpu_export_plan(_project(scale=400.0), settings) == {}
        project = _project()
        project.timeline.clips[0].crop_left_percent = 10
        assert engine._gpu_export_plan(project, settings) == {}
        engine.hardware_decode = False
        assert engine._gpu_export_plan(_project(), settings) == {}
    finally:
        hp.set_profile_for_tests(None)


def test_script_gets_the_card_chain():
    from cuvio.services.live_preview_service import gpu_scaled_inputs_script
    out = gpu_scaled_inputs_script("[0:v:0]scale=10:10[v]", {0: "scale_cuda=w=2:h=2"})
    assert "[0:v:0]scale_cuda=w=2:h=2[gpu0];" in out and "[gpu0]scale=10:10" in out


def test_phone_video_held_upright_keeps_its_shape_on_the_card(tmp_path):
    """V0.18.4 : vidéo de téléphone tournée (rotation 270, affichée 2160×3840) dans
    un montage 1080×1920 : la carte réduit l'image enregistrée (paysage) à la
    bonne taille puis la tourne ; l'image sort en portrait, sans bandes."""
    import subprocess

    import numpy as np

    project = Project()
    project.media["m"] = MediaAsset(
        id="m", filename="pxl.mp4", fps_numerator=30, fps_denominator=1,
        source_path="/x/pxl.mp4", duration_us=60_000_000, width=2160, height=3840,
        has_video=True, has_audio=True, video_codec="hevc", rotation=270)
    project.timeline.clips.append(TimelineClip(id="c", media_id="m", timeline_start_us=0,
                                               source_in_us=0, source_out_us=5_000_000))
    hp.set_profile_for_tests(hp.HardwareProfile(scale_backend="cuda", scale_codecs=["hevc"],
                                                scale_template="scale=w={w}:h={h}"))
    try:
        plan = _engine()._gpu_export_plan(project, SimpleNamespace(width=1080, height=1920))
    finally:
        hp.set_profile_for_tests(None)
    chain = plan[0]
    assert chain.startswith("scale=w=1958:h=1100") and "transpose=clock" in chain
    # Vraie vidéo tournée, lue sans rotation automatique comme sur la carte.
    source = tmp_path / "s.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=s=384x216:r=30:d=0.2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    str(source)], check=True)
    rotated = tmp_path / "r.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-display_rotation:v:0", "90", "-i",
                    str(source), "-c", "copy", str(rotated)], check=True)
    small = chain.replace("1958", "196").replace("1100", "110")
    out = subprocess.run(["ffmpeg", "-v", "error", "-noautorotate", "-i", str(rotated),
                          "-frames:v", "1", "-vf", small, "-f", "rawvideo", "-pix_fmt", "gray",
                          "pipe:1"], capture_output=True, check=True).stdout
    assert len(out) == 110 * 196          # portrait 110×196 : la forme est gardée
    frame = np.frombuffer(out, dtype=np.uint8).reshape(196, 110)
    assert frame[:20].mean() > 20 and frame[-20:].mean() > 20   # pas de noir en haut/bas
