"""V0.18.3 : Claude aux commandes de tout Cuvio — onglet IA (autozoom,
stabilisation, flou des visages, recadrage sur un sujet, changements de plan,
silences), pile d'effets, images-clés, incrustations, format, coupes J / L,
sous-titres, temps de la musique, montage sur la musique, autre moment,
fichiers du PC ; manuel et relecture du montage ; export 4K moins gourmand."""
import os
import subprocess
import tempfile
import time

import pytest


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def window(app):
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cdclaude183-")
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


def _ff(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


@pytest.fixture(scope="module")
def rush(tmp_path_factory):
    folder = tmp_path_factory.mktemp("rushs183")
    _ff("-f", "lavfi", "-i", "testsrc=s=320x180:d=6:r=25", "-f", "lavfi", "-i",
        "sine=f=440:d=6", "-shortest", "-pix_fmt", "yuv420p", str(folder / "plan A.mp4"))
    # Paroles hachées : son 1 s, silence 1 s…
    _ff("-f", "lavfi", "-i", "testsrc2=s=320x180:d=8:r=25", "-f", "lavfi", "-i",
        "aevalsrc='if(lt(mod(t,2),1),0.5*sin(2*PI*300*t),0)':d=8", "-shortest",
        "-pix_fmt", "yuv420p", str(folder / "parle.mp4"))
    # Deux plans très différents (changement de plan à 3 s).
    _ff("-f", "lavfi", "-i", "color=c=red:s=320x180:d=3:r=25", "-f", "lavfi", "-i",
        "testsrc=s=320x180:d=3:r=25", "-filter_complex", "[0][1]concat=n=2:v=1:a=0",
        "-pix_fmt", "yuv420p", str(folder / "deux plans.mp4"))
    # Rush vertical (autre format) et une photo.
    _ff("-f", "lavfi", "-i", "testsrc=s=180x320:d=4:r=25", "-pix_fmt", "yuv420p",
        str(folder / "vertical.mp4"))
    _ff("-f", "lavfi", "-i", "testsrc=s=640x480", "-frames:v", "1", str(folder / "photo.png"))
    # Une « musique » : un clic tous les 0,5 s (120 bpm), 20 s.
    _ff("-f", "lavfi", "-i",
        "aevalsrc='0.8*sin(2*PI*880*t)*exp(-40*mod(t,0.5))+0.1*sin(2*PI*110*t)':d=20",
        "-ar", "44100", str(folder / "musique.wav"))
    return folder


def _wait(app, predicate, timeout=30.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return False


def call(app, window, method, params=None, timeout=90.0):
    answers = []
    window.claude_link.tools(method, params or {}, answers.append)
    assert _wait(app, lambda: answers, timeout), method
    return answers[0]


def ok(app, window, method, params=None, **kw):
    answer = call(app, window, method, params, **kw)
    assert answer["ok"], answer
    return answer.get("data", answer)


def job_end(app, window, data, timeout=240):
    job_id = data["job_id"]
    end = time.time() + timeout
    while time.time() < end:
        state = ok(app, window, "get_job", {"job_id": job_id, "wait": 5})
        if state["etat"] != "en_cours":
            return state
    raise AssertionError(f"job {job_id} toujours en cours")


@pytest.fixture()
def edit(app, window, rush):
    window.controller.new_project()
    media = {m["nom"]: m["id"] for m in ok(app, window, "import_media",
                                              {"paths": [str(rush)]})["medias"]}
    data = ok(app, window, "assemble", {"segments": [
        {"media_id": media["plan A.mp4"], "start": 0, "end": 3},
        {"media_id": media["parle.mp4"], "start": 0, "end": 8},
        {"media_id": media["deux plans.mp4"], "start": 0, "end": 6},
    ]})
    return media, [c["clip_id"] for c in data["clips"]]


def test_tool_list_covers_all_of_cuvio(app, window):
    from cuvio.claude_connector.mcp_server import INSTRUCTIONS, TOOLS

    names = {tool["name"] for tool in TOOLS}
    for name in ("auto_zoom", "stabilize", "cutout_subject", "blur_faces", "reframe_subject",
                 "detect_scenes", "remove_silences", "clip_effects", "animate_clip",
                 "layout_clips", "set_format", "audio_edit", "edit_subtitles", "music_beats",
                 "music_edit", "swap_moment", "find_files", "get_manual", "review_edit"):
        assert name in names
        assert name in window.claude_link.tools.handlers
    assert "get_manual" in INSTRUCTIONS and "review_edit" in INSTRUCTIONS
    assert "onglet IA" in INSTRUCTIONS
    from cuvio.ui.claude_link import ACTIVITY_LABELS

    assert names - {"get_status", "get_timeline", "list_media", "get_transcript", "get_frame",
                    "list_commands", "search_sounds"} <= set(ACTIVITY_LABELS)


def test_manual_and_guide_explain_every_tool(app, window):
    data = ok(app, window, "get_manual")
    text = str(data)
    for name in ("auto_zoom", "reframe_subject", "clip_effects", "animate_clip",
                 "layout_clips", "music_beats", "music_edit", "remove_silences",
                 "swap_moment", "review_edit", "edit_subtitles", "find_files"):
        assert name in text, name
    guide = ok(app, window, "get_editing_guide", {"style": "short_viral"})
    assert "recettes" in guide and "structure" in guide["style"]
    assert any("get_media_frames" in step for step in guide["methode"])
    effects = ok(app, window, "list_effects")
    assert any(e["id"] == "vignette" for e in effects["effets_pile"])
    assert "pip_haut_droite" in effects["mises_en_page"] and "9:16" in effects["formats"]


def test_clip_effects_animate_layout_in_one_undo_each(app, window, rush, edit):
    media, ids = edit
    history = window.controller.history
    data = ok(app, window, "clip_effects", {"items": [
        {"clip_ids": [ids[0]], "effect": "vignette", "amount": 40},
        {"clip_id": ids[1], "effect": "flash", "keyframes": [[3.2, 100], [3.6, 0]]},
        {"time": 12.0, "effect": "grain", "amount": 25},
    ]})
    assert data["annuler"].startswith("Claude : Effets de clip")
    clips = {c.id: c for c in window.controller.project.timeline.clips}
    assert clips[ids[0]].effects[0].kind == "vignette"
    assert clips[ids[0]].effects[0].amount == 40
    flash = clips[ids[1]].effects[0]
    assert len(clips[ids[1]].keyframes_for(flash.property_name)) == 2
    assert clips[ids[2]].effects[0].kind == "grain"
    ok(app, window, "undo")
    assert not any(c.effects for c in window.controller.project.timeline.clips)
    assert history.can_redo
    ok(app, window, "redo")

    ok(app, window, "animate_clip", {"items": [{"clip_id": ids[0], "keyframes": [
        {"time": 0, "scale": 100}, {"time": 2.9, "scale": 115, "x": 20, "easing": "ralentit",
                                    "rotation": 3}]}]})
    clip = next(c for c in window.controller.project.timeline.clips if c.id == ids[0])
    assert len(clip.keyframes_for("scale_percent")) == 2
    assert clip.keyframes_for("scale_percent")[-1].value == pytest.approx(115)
    assert clip.keyframes_for("rotation_degrees")

    # Insert photo en image dans l'image, bordure et coins arrondis.
    placed = ok(app, window, "assemble", {"segments": [
        {"media_id": media["photo.png"], "start": 0, "end": 2}], "track": "V2", "at": 4})
    placed_ids = [c["clip_id"] for c in placed["clips"]]
    ok(app, window, "layout_clips", {"clip_ids": placed_ids, "preset": "pip_haut_droite",
                                     "border": 2, "corner_radius": 15})
    photo = next(c for c in window.controller.project.timeline.clips
                 if c.id == placed_ids[0])
    assert photo.scale_percent < 60 and photo.corner_radius_percent == pytest.approx(15)
    bad = call(app, window, "layout_clips", {"clip_ids": [ids[0]], "preset": "nimporte"})
    assert not bad["ok"]


def test_format_review_and_checklist_find_black_bars(app, window, rush):
    window.controller.new_project()
    media = {m["nom"]: m["id"] for m in ok(app, window, "import_media",
                                              {"paths": [str(rush)]})["medias"]}
    ok(app, window, "assemble", {"segments": [
        {"media_id": media["plan A.mp4"], "start": 0, "end": 6},
        {"media_id": media["vertical.mp4"], "start": 0, "end": 4},
        {"media_id": media["parle.mp4"], "start": 0, "end": 8},
    ]})
    project = window.controller.project
    # Le rush vertical sans fond flou : bandes noires.
    for clip in project.timeline.clips:
        clip.effects = [e for e in clip.effects if e.kind != "fond_flou"]
    review = ok(app, window, "review_edit", {"style": "short_viral"})
    text = str(review["problemes"])
    assert "bandes noires" in text and "vertical.mp4" in text
    assert "pas de musique" in text and "photo" in text
    assert "plan de 8.0 s" in text or "plan de 6.0 s" in text
    assert review["stats"]["rushs_regardes"].startswith("0/")
    ok(app, window, "get_media_frames", {"media_id": media["deux plans.mp4"], "count": 2})
    assert media["deux plans.mp4"] in window.claude_link.tools.editor.viewed
    data = ok(app, window, "set_format", {"format": "9:16"})
    assert (project.settings.width, project.settings.height) == (1080, 1920)
    assert "9:16" in data["annuler"]


def test_subtitles_corrected_by_id(app, window, rush, edit):
    from cuvio.core.models.subtitle import SubtitleCue

    controller = window.controller
    controller.set_subtitles([SubtitleCue(0, 1_500_000, "bonjour a tous"),
                              SubtitleCue(1_600_000, 3_000_000, "on va a rome"),
                              SubtitleCue(3_100_000, 4_000_000, "euh")])
    cues = ok(app, window, "get_transcript")["sous_titres"]
    assert all("id" in c for c in cues)
    data = ok(app, window, "edit_subtitles", {
        "changes": [{"id": cues[1]["id"], "text": "On va à Rome !"}],
        "delete": [cues[2]["id"]], "position_y_percent": 68, "word_effect": "emphasis"})
    texts = [c.text for c in controller.project.subtitles]
    assert texts == ["bonjour a tous", "On va à Rome !"]
    assert controller.project.subtitle_track.position_y_percent == pytest.approx(68)
    assert controller.project.subtitle_track.word_effect == "emphasis"
    assert data["annuler"] == "Claude : Sous-titres corrigés"


def test_jl_cut_and_find_files(app, window, rush, edit):
    _media, ids = edit
    ok(app, window, "audio_edit", {"items": [{"clip_id": ids[0], "action": "l_cut",
                                              "seconds": 0.5}]})
    timeline = window.controller.project.timeline
    assert any(c.linked_video_id for c in timeline.clips if not timeline.is_video_track(c.track))
    found = ok(app, window, "find_files", {"kind": "musique", "folder": str(rush)})
    assert any(f["chemin"].endswith("musique.wav") for f in found["fichiers"])
    images = ok(app, window, "find_files", {"kind": "image", "folder": str(rush),
                                            "query": "photo"})
    assert len(images["fichiers"]) == 1


def test_music_beats_in_timeline_time(app, window, rush, edit):
    media, _ids = edit
    ok(app, window, "add_music", {"media_id": media["musique.wav"], "start": 2,
                                  "loop": False, "fit_to_edit": False, "duck": False})
    data = ok(app, window, "music_beats", {}, timeout=120)
    if data.get("etat") == "en_cours":
        data = job_end(app, window, data)
    result = data["resultat"]
    assert result["repere"] == "timeline"
    beats = result["temps"]
    assert len(beats) > 10 and beats[0] >= 2.0
    steps = [b - a for a, b in zip(beats, beats[1:])]
    assert sorted(steps)[len(steps) // 2] == pytest.approx(0.5, abs=0.06)


def test_ai_scene_cuts_and_silences(app, window, rush, edit):
    _media, ids = edit
    timeline = window.controller.project.timeline
    before = len(timeline.clips)
    state = job_end(app, window, ok(app, window, "detect_scenes", {"clip_ids": [ids[2]]}))
    assert state["etat"] == "fini", state
    assert len(timeline.clips) == before + 1
    assert any(abs(t - 14.0) < 0.3 for t in state["resultat"]["coupes_timeline"])

    duration = timeline.duration_us
    state = job_end(app, window, ok(app, window, "remove_silences", {"clip_ids": [ids[1]]}))
    assert state["etat"] == "fini", state
    assert timeline.duration_us < duration - 2_000_000
    assert state["resultat"]["secondes_traitees"] > 2


def test_ai_autozoom_stabilize_faces_reframe(app, window, rush, edit):
    _media, ids = edit
    for tool, params in (("auto_zoom", {"clip_ids": [ids[1]]}),
                         ("stabilize", {"clip_ids": [ids[0]], "mode": "douce"}),
                         ("blur_faces", {"clip_id": ids[0]}),
                         ("cutout_subject", {"clip_id": ids[0], "background": "flou",
                                             "quality": "rapide"})):
        state = job_end(app, window, ok(app, window, tool, params))
        assert state["etat"] in ("fini", "echec"), state
        assert "fait" in state["resultat"], state
        assert not window.autozoom_controller.is_running
    # Le sujet : un rectangle au centre de la mire, cadré dans un montage vertical.
    ok(app, window, "set_format", {"format": "9:16"})
    state = job_end(app, window, ok(app, window, "reframe_subject", {
        "clip_id": ids[0], "rect": [0.4, 0.3, 0.2, 0.4], "zoom": 1.2}))
    assert state["etat"] in ("fini", "echec"), state
    if state["etat"] == "fini":
        clip = next(c for c in window.controller.project.timeline.clips if c.id == ids[0])
        assert clip.scale_percent > 100 or clip.keyframes_for("scale_percent")


def test_job_cancel_stops_controller(app, window, rush, edit):
    _media, ids = edit
    data = ok(app, window, "stabilize", {"clip_ids": ids})
    state = ok(app, window, "get_job", {"job_id": data["job_id"], "cancel": True})
    final = job_end(app, window, state)
    assert final["etat"] in ("annule", "fini")
    assert _wait(app, lambda: not window.stabilization_controller.is_running, 30)


def test_export_4k_uses_fewer_card_jobs():
    from types import SimpleNamespace

    from cuvio.engines.export_engine import ExportEngine

    big = SimpleNamespace(video_encoder="h264_nvenc", width=2160, height=3840)
    hd = SimpleNamespace(video_encoder="h264_nvenc", width=1080, height=1920)
    soft = SimpleNamespace(video_encoder="libx264", width=2160, height=3840)
    assert ExportEngine._parallel_limit(big, 8) == 3
    assert ExportEngine._parallel_limit(hd, 8) == 4
    assert ExportEngine._parallel_limit(soft, 8) == 9
