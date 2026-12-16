"""V0.18.2 : Claude habille le montage (couleur, zooms et effets en lots, sons et
mèmes en lots, titres en lots, vitesse, voix propre, musique répétée, guide de
montage, « pas encore fait ») ; export qui ne tombe plus sur une erreur vide."""
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

import pytest


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def window(app):
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cdclaude182-")
    os.environ["CUVIO_NO_TOUR"] = "1"
    from cuvio.ui.main_window import MainWindow

    MainWindow._offer_recovery = lambda self: None
    win = MainWindow()
    win.resize(1280, 800)
    win.show()
    app.processEvents()
    yield win
    win.claude_link.shutdown()
    win.hide()
    win.deleteLater()


@pytest.fixture(scope="module")
def rush(tmp_path_factory):
    folder = tmp_path_factory.mktemp("rushs182")
    for name, source, tone in (("plan A.mp4", "testsrc", 440), ("plan B.mp4", "testsrc2", 660)):
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        f"{source}=s=320x180:d=6:r=25", "-f", "lavfi", "-i",
                        f"sine=f={tone}:d=6", "-shortest", "-pix_fmt", "yuv420p",
                        str(folder / name)], check=True)
    # Un rush avec un éclat de son à 3 s (rire, cri).
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x180:d=6:r=25",
                    "-f", "lavfi", "-i",
                    "aevalsrc='0.02*sin(2*PI*300*t)+if(between(t,3,4),0.8*sin(2*PI*500*t),0)':d=6",
                    "-shortest", "-pix_fmt", "yuv420p", str(folder / "rire.mp4")], check=True)
    return folder


def _wait(app, predicate, timeout=30.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return False


def call(app, window, method, params=None, timeout=60.0):
    answers = []
    window.claude_link.tools(method, params or {}, answers.append)
    assert _wait(app, lambda: answers, timeout), method
    return answers[0]


def ok(app, window, method, params=None, **kw):
    answer = call(app, window, method, params, **kw)
    assert answer["ok"], answer
    return answer.get("data", answer)


def _edit(app, window, rush):
    window.controller.new_project()
    media = {m["nom"]: m["id"] for m in ok(app, window, "import_media",
                                           {"paths": [str(rush)]})["medias"]}
    data = ok(app, window, "assemble", {"segments": [
        {"media_id": media["plan A.mp4"], "start": 0, "end": 3},
        {"media_id": media["plan B.mp4"], "start": 0, "end": 3}]})
    return media, data


def test_assemble_reminds_what_is_missing_and_guide(app, window, rush):
    _media, data = _edit(app, window, rush)
    missing = " ".join(data["pas_encore_fait"])
    for word in ("couleur", "zooms", "sons", "titres", "musique", "sous-titres"):
        assert word in missing
    guide = ok(app, window, "get_editing_guide", {"style": "short_viral"})
    assert guide["style"]["nom"].startswith("Short") and len(guide["methode"]) >= 6
    assert "vlog_fun" in guide["styles_possibles"] and guide["pas_encore_fait"]
    catalogue = ok(app, window, "list_effects")
    assert "punchy" in catalogue["couleur"]["presets"] and "zoom_alterne" in catalogue["effets_speciaux"]
    assert "arret_sur_image" in catalogue["vitesse"]


def test_effects_titles_and_sounds_in_batches(app, window, rush):
    _edit(app, window, rush)
    controller = window.controller
    timeline = controller.project.timeline
    ok(app, window, "apply_effect", {"items": [
        {"effect": "punch_in", "time": 1.0, "with_sound": False},
        {"effect": "secousse", "time": 4.0, "with_sound": False},
        {"effect": "zoom_alterne"}]})
    assert controller.history.undo_label == "Claude : Effets (3)"
    assert all(c.property_keyframes or c.applied_recipes or c.scale_percent != 100
               for c in timeline.clips if timeline.is_video_track(c.track))
    ok(app, window, "add_title", {"items": [
        {"text": "C'EST PARTI", "start": 0, "duration": 1.5, "preset": "builtin-social-yellow",
         "animation_in": "pop"},
        {"text": "Chapitre 2", "start": 3, "duration": 1.5}]})
    assert [t.text for t in controller.project.timeline.sorted_title_clips()] == [
        "C'EST PARTI", "Chapitre 2"]
    sounds = ok(app, window, "search_sounds", {"query": "whoosh", "limit": 2})["sons"]
    data = ok(app, window, "add_sound", {"items": [
        {"sound_id": sounds[0]["id"], "time": 2.9},
        {"sound_id": sounds[-1]["id"], "time": 5.0, "volume_db": -6}]})
    assert len(data["clips"]) == 2 and controller.history.undo_label == "Claude : Sons (2)"
    controller.undo()
    assert len(controller.project.timeline.clips) == 2           # un seul Ctrl+Z
    # Un lot qui échoue au 2e élément n'ajoute rien.
    labels = controller.history.undo_label
    bad = call(app, window, "apply_effect", {"items": [
        {"effect": "punch_in", "time": 1.0}, {"effect": "inexistant", "time": 2}]})
    assert not bad["ok"] and controller.history.undo_label == labels


def test_color_presets_auto_color_job_and_neutral(app, window, rush):
    _edit(app, window, rush)
    controller = window.controller
    ok(app, window, "color_grade", {"mode": "punchy"})
    clips = [c for c in controller.project.timeline.clips]
    assert all(c.contrast_percent == pytest.approx(18) and c.saturation_percent == pytest.approx(118)
               for c in clips)
    ok(app, window, "color_grade", {"mode": "neutre"})
    assert all(c.contrast_percent == 0 and c.saturation_percent == 100
               for c in controller.project.timeline.clips)
    job = ok(app, window, "color_grade", {"mode": "auto", "then": {"saturation_percent": 110}})
    done = ok(app, window, "get_job", {"job_id": job["job_id"], "wait": 40}, timeout=60)
    assert done["etat"] == "fini", done
    assert done["resultat"]["plans_corriges"] == 2
    assert controller.history.undo_label.startswith("Claude : Couleur automatique")
    assert any(c.contrast_percent or c.exposure_ev or c.saturation_percent != 100
               for c in controller.project.timeline.clips)
    assert not call(app, window, "color_grade", {"mode": "fluo"})["ok"]


def test_speed_effects_and_clean_voice(app, window, rush):
    _edit(app, window, rush)
    controller = window.controller
    first, second = controller.project.timeline.sorted_clips()
    ok(app, window, "speed_effect", {"items": [
        {"kind": "vitesse", "clip_id": second.id, "speed_percent": 200},
        {"kind": "arret_sur_image", "time": 1.0, "duration": 0.8}]})
    timeline = controller.project.timeline
    assert any(c.is_freeze_frame for c in timeline.clips)
    assert any(c.speed_percent == 200 for c in timeline.clips)
    assert controller.history.undo_label == "Claude : Vitesse (2)"
    assert not call(app, window, "speed_effect", {"kind": "teleportation", "time": 1})["ok"]
    ok(app, window, "clean_audio")
    assert any(c.voice_settings or c.voice_enhancement_enabled
               for c in controller.project.timeline.clips)


def test_music_loops_to_the_end_of_the_edit(app, window, rush, tmp_path):
    _edit(app, window, rush)
    music = tmp_path / "boucle.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=f=220:d=2.5", str(music)],
                   check=True)
    data = ok(app, window, "add_music", {"path": str(music), "duck": False})
    timeline = window.controller.project.timeline
    music_clips = sorted((c for c in timeline.clips if not timeline.is_video_track(c.track)),
                         key=lambda c: c.timeline_start_us)
    assert len(music_clips) == 3 and len(data["clips"]) == 3
    assert abs(music_clips[-1].timeline_end_us - 6_000_000) <= 60_000
    for before, after in zip(music_clips, music_clips[1:]):
        assert after.timeline_start_us == before.timeline_end_us


def test_rush_report_has_loudness_peaks(app, window, rush):
    window.controller.new_project()
    media = {m["nom"]: m["id"] for m in ok(app, window, "import_media",
                                           {"paths": [str(rush / "rire.mp4")]})["medias"]}
    job = ok(app, window, "analyze_rushes", {"transcribe": False})
    ok(app, window, "get_job", {"job_id": job["job_id"], "wait": 40}, timeout=60)
    report = ok(app, window, "get_rush_analysis", {"media_id": media["rire.mp4"]})
    volume = report["par_seconde"]["volume"]
    assert len(volume) == 6 and volume[3] == "9" and int(volume[0]) <= 2
    assert report["pics_de_son"] == [3]


def test_subtitles_can_stay_hidden(app, window, rush):
    from PySide6.QtCore import QTimer

    from cuvio.core.models.subtitle import SubtitleCue

    _edit(app, window, rush)
    transcription = window.transcription_controller

    def fake_start(choice):
        QTimer.singleShot(10, lambda: transcription.completed.emit(
            [SubtitleCue(0, 1_000_000, "Bonjour")]))

    with mock.patch.object(type(transcription), "is_running",
                           new_callable=mock.PropertyMock, side_effect=[False, True]), \
            mock.patch.object(window, "_start_transcription", side_effect=fake_start):
        job = ok(app, window, "make_subtitles", {"burn_in": False, "style": "hormozi"})
    ok(app, window, "get_job", {"job_id": job["job_id"], "wait": 10})
    track = window.controller.project.subtitle_track
    assert not track.burn_in and not track.visible and track.style_id == "hormozi"
    assert ok(app, window, "get_transcript")["sous_titres"][0]["texte"] == "Bonjour"


# -- export ------------------------------------------------------------------------------


def test_unexpected_segment_error_falls_back_to_a_single_block(tmp_path):
    from cuvio.core.models.project import Project
    from cuvio.engines import export_presets as ep
    from cuvio.engines.export_engine import ExportEngine
    from cuvio.services.media_library import MediaLibrary

    video = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x180:d=2:r=25",
                    "-f", "lavfi", "-i", "sine=d=2", "-shortest", "-pix_fmt", "yuv420p",
                    str(video)], check=True)
    project = Project()
    asset, _ = MediaLibrary().import_file(project, video)
    from cuvio.engines.timeline_engine import TimelineEngine

    TimelineEngine(project.timeline).insert_media(asset)
    engine = ExportEngine()
    engine.parallel_segments = True
    cpu = {name: name for name in ("libx264", "aac")}
    cpu.update(h264_hw=None, hevc_hw=None)
    settings = ep.build_export_settings(project, ep.ExportChoice(), cpu)
    logged = []
    with mock.patch("cuvio.engines.segment_export.plan_segments",
                    return_value=[(0, 1_000_000), (1_000_000, 2_000_000)]), \
            mock.patch.object(ExportEngine, "_export_segmented", side_effect=MemoryError()), \
            mock.patch("cuvio.engines.export_engine.diagnostic_log",
                       side_effect=lambda event, **data: logged.append((event, data))):
        result = engine.export(project, tmp_path / "out.mp4", settings=settings)
    assert result.output_path.is_file()
    events = dict(logged)
    assert "export_segments_unexpected" in events
    assert "MemoryError" in events["export_segments_unexpected"]["traceback"]


def test_queue_names_an_unexpected_error(app):
    from cuvio.services import export_queue

    thread = export_queue._JobThread(mock.Mock(export=mock.Mock(side_effect=MemoryError())),
                                     mock.Mock())
    messages = []
    thread.failed.connect(messages.append)
    thread.run()
    assert messages == ["Erreur inattendue pendant l’export : MemoryError"]
