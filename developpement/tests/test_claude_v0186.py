"""V0.18.6 : Claude va chercher des images et vidéos libres sur internet et les
pose, écoute le son du montage (voix, musique, sons), pose des cartes animées,
fait d'autres versions (Short 9:16), traduit les sous-titres, prépare la
publication (titre, description, chapitres, miniature, crédits), se sert de
« Mes styles » et du profil de montage de l'utilisateur, et corrige seul ce que
sa relecture trouve. Aucun accès réseau : les banques sont simulées."""
import base64
import io
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

import pytest


# -- banques d'images (sans réseau) ------------------------------------------------------

OPENVERSE = {"results": [
    {"id": "a1", "title": "Colosseum at dusk", "creator": "Ana", "license": "by",
     "license_version": "2.0", "license_url": "https://cc/by", "foreign_landing_url": "https://f/a1",
     "url": "https://img/a1.jpg", "thumbnail": "https://thumb/a1", "width": 2000, "height": 1300},
    {"id": "a2", "title": "Rome NC", "creator": "Bo", "license": "by-nc", "license_version": "4.0",
     "url": "https://img/a2.jpg", "thumbnail": "https://thumb/a2"},
    {"id": "a3", "title": "Trevi", "creator": "", "license": "cc0", "url": "https://img/a3.png",
     "thumbnail": "https://thumb/a3", "width": 800, "height": 600},
]}
WIKIMEDIA = {"query": {"pages": {
    "10": {"pageid": 10, "index": 2, "title": "File:Rome street.webm", "imageinfo": [{
        "url": "https://up/rome.webm", "thumburl": "https://up/rome.jpg", "mime": "video/webm",
        "width": 1920, "height": 1080, "descriptionurl": "https://commons/rome",
        "extmetadata": {"LicenseShortName": {"value": "CC BY-SA 4.0"},
                        "Artist": {"value": "<a href='x'>Carla</a>"}}}]},
    "11": {"pageid": 11, "index": 1, "title": "File:Logo.png", "imageinfo": [{
        "url": "https://up/logo.png", "mime": "image/png", "width": 500, "height": 500,
        "extmetadata": {"LicenseShortName": {"value": "Fair use"}}}]},
}}}
PEXELS_VIDEOS = {"videos": [{"id": 7, "url": "https://www.pexels.com/video/coffee-pouring-7/",
                             "image": "https://px/7.jpg", "duration": 12,
                             "user": {"name": "Dan"},
                             "video_files": [
                                 {"file_type": "video/mp4", "width": 3840, "height": 2160,
                                  "link": "https://px/7-4k.mp4"},
                                 {"file_type": "video/mp4", "width": 1920, "height": 1080,
                                  "link": "https://px/7-hd.mp4"}]}]}
PIXABAY = {"hits": [{"id": 5, "pageURL": "https://pixabay/5", "tags": "cat, cute",
                     "previewURL": "https://pb/5s.jpg", "largeImageURL": "https://pb/5.jpg",
                     "imageWidth": 1200, "imageHeight": 800, "user": "Eve"}]}


def test_banks_keep_only_free_licenses():
    from cuvio.claude_connector import web_visuals as wv

    found = wv.search_openverse("rome", limit=8, orientation="paysage",
                                get_json=lambda url, **_: OPENVERSE)
    assert [v.id for v in found] == ["ov:a1", "ov:a3"]          # le « NC » est écarté
    assert found[0].credit_required and not found[1].credit_required
    assert "Ana" in found[0].credit_line()
    wm = wv.search_wikimedia("rome", limit=8, kind="any", get_json=lambda url, **_: WIKIMEDIA)
    assert [v.id for v in wm] == ["wm:10"]                      # « Fair use » écarté
    assert wm[0].kind == "video" and wm[0].share_alike and wm[0].author == "Carla"
    seen = []
    videos = wv.search_pexels("coffee", limit=4, kind="video", orientation=None, key="K",
                              get_json=lambda url, **kw: seen.append(kw) or PEXELS_VIDEOS)
    assert videos[0].download_url.endswith("7-hd.mp4")           # le plus proche du 1080p
    assert seen[0]["headers"]["Authorization"] == "K"
    assert videos[0].title == "coffee pouring"
    photos = wv.search_pixabay("cat", limit=2, kind="photo", orientation="paysage", key="K",
                               get_json=lambda url, **_: PIXABAY)
    assert photos[0].download_url == "https://pb/5.jpg" and not photos[0].credit_required


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def window(app):
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cdclaude186-")
    os.environ["CUVIO_NO_TOUR"] = "1"
    os.environ["CUVIO_MY_STYLES"] = str(Path(os.environ["LOCALAPPDATA"]) / "styles.json")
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
    folder = tmp_path_factory.mktemp("rushs186")
    # Une « voix » faible et une autre forte (deux plans inégaux).
    _ff("-f", "lavfi", "-i", "testsrc=s=320x180:d=10:r=25", "-f", "lavfi", "-i",
        "aevalsrc=0.04*sin(2*PI*300*t):d=10", "-shortest", "-pix_fmt", "yuv420p",
        str(folder / "faible.mp4"))
    _ff("-f", "lavfi", "-i", "testsrc2=s=320x180:d=10:r=25", "-f", "lavfi", "-i",
        "aevalsrc=0.3*sin(2*PI*300*t):d=10", "-shortest", "-pix_fmt", "yuv420p",
        str(folder / "forte.mp4"))
    _ff("-f", "lavfi", "-i", "testsrc=s=180x320:d=4:r=25", "-pix_fmt", "yuv420p",
        str(folder / "vertical.mp4"))
    # Musique très forte.
    _ff("-f", "lavfi", "-i", "aevalsrc=0.5*sin(2*PI*660*t):d=30", "-ar", "44100",
        str(folder / "musique.wav"))
    _ff("-f", "lavfi", "-i", "testsrc=s=640x400", "-frames:v", "1", str(folder / "web.png"))
    return folder


def _wait(app, predicate, timeout=30.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return False


def call(app, window, method, params=None, timeout=120.0):
    answers = []
    window.claude_link.tools(method, params or {}, answers.append)
    assert _wait(app, lambda: answers, timeout), method
    return answers[0]


def ok(app, window, method, params=None, **kw):
    answer = call(app, window, method, params, **kw)
    assert answer["ok"], answer
    return answer.get("data", answer)


def job_end(app, window, data, timeout=240):
    if data.get("etat") and data["etat"] != "en_cours":
        return data
    end = time.time() + timeout
    while time.time() < end:
        state = ok(app, window, "get_job", {"job_id": data["job_id"], "wait": 5})
        if state["etat"] != "en_cours":
            return state
    raise AssertionError("job toujours en cours")


@pytest.fixture()
def edit(app, window, rush):
    window.controller.new_project()
    media = {m["nom"]: m["id"] for m in ok(app, window, "import_media",
                                              {"paths": [str(rush)]})["medias"]}
    data = ok(app, window, "assemble", {"segments": [
        {"media_id": media["faible.mp4"], "start": 0, "end": 8},
        {"media_id": media["forte.mp4"], "start": 0, "end": 8},
    ]})
    return media, [c["clip_id"] for c in data["clips"]]


def test_every_new_tool_is_listed_and_explained(app, window):
    from cuvio.claude_connector.mcp_server import INSTRUCTIONS, SERVER_VERSION, TOOLS
    from cuvio.ui.claude_link import ACTIVITY_LABELS

    new = {"search_visuals", "add_visual", "listen_audio", "fix_edit", "add_card",
           "make_version", "translate_subtitles", "publish_kit", "use_style"}
    names = {t["name"] for t in TOOLS}
    assert new <= names and new <= set(window.claude_link.tools.handlers)
    assert new <= set(ACTIVITY_LABELS)
    assert SERVER_VERSION.startswith(("0.18", "0.19", "0.20", "0.21", "0.22", "0.23", "0.24", "1.0", "1.1", "1.2", "1.3", "1.4", "1.5", "1.6", "1.7", "1.8", "1.9", "1.10", "1.11", "1.12", "1.13"))
    web = next(t for t in TOOLS if t["name"] == "search_visuals")
    assert web["annotations"]["openWorldHint"] is True
    assert "search_visuals" in INSTRUCTIONS and "listen_audio" in INSTRUCTIONS
    manual = str(ok(app, window, "get_manual"))
    for name in new:
        assert name in manual, name
    guide = ok(app, window, "get_editing_guide")
    assert any("fix_edit" in step for step in guide["methode"])
    assert window.commands.registry.get("claude.keys") is not None


def test_search_and_place_a_web_visual(app, window, edit, rush):
    web = window.claude_link.tools.web
    png = (rush / "web.png").read_bytes()
    web.fetch_json = lambda url, **_: OPENVERSE
    web.fetch = lambda url, **_: png

    class Stream(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            self.close()

    web.fetch_stream = lambda request: Stream(png)
    answer = call(app, window, "search_visuals", {"query": "colosseum", "source": "openverse"})
    assert answer["ok"], answer
    text = json.loads(answer["content"][0]["text"])
    assert [r["visual_id"] for r in text["resultats"]] == ["ov:a1", "ov:a3"]
    assert answer["content"][1]["type"] == "image"
    base64.b64decode(answer["content"][1]["data"])
    window.controller.project_path = None
    data = job_end(app, window, ok(app, window, "add_visual", {
        "visual_id": "ov:a1", "time": 2.0, "duration": 3}))
    assert data["etat"] == "fini", data
    result = data["resultat"]
    timeline = window.controller.project.timeline
    clip = next(c for c in timeline.clips if c.id == result["clip_id"])
    assert clip.track != timeline.video_track_ids[0]            # au-dessus du plan qui parle
    assert clip.timeline_start_us == 2_000_000 and clip.duration_us == 3_000_000
    assert "scale_percent" in clip.property_keyframes            # mouvement lent
    assert "Ana" in result["credit"]
    from cuvio.claude_connector.web_visuals import project_credits, read_credit

    assert read_credit(result["fichier"])["license"].startswith("CC BY")
    assert any("Ana" in line for line in project_credits(window.controller.project))
    # Incrustation dans un coin.
    data = job_end(app, window, ok(app, window, "add_visual", {
        "visual_id": "ov:a3", "time": 9.0, "mode": "incrustation", "corner": "bas_gauche"}))
    clip = next(c for c in timeline.clips if c.id == data["resultat"]["clip_id"])
    assert clip.scale_percent < 60
    # Un id inconnu est refusé clairement.
    assert "search_visuals" in call(app, window, "add_visual", {"visual_id": "x", "time": 1})["error"]


def test_listen_audio_hears_levels_and_fix_balances_them(app, window, edit, rush):
    media, clips = edit
    ok(app, window, "add_music", {"path": str(rush / "musique.wav"), "volume_db": 0,
                                  "duck": False})
    data = job_end(app, window, ok(app, window, "listen_audio"))
    assert data["etat"] == "fini", data
    result = data["resultat"]
    summary = result["resume"]
    assert summary["plans_voix"] == 2 and summary["musiques"] >= 1
    problems = " ".join(p["probleme"] for p in result["problemes"])
    assert "musique couvre la voix" in problems
    assert "plus faible" in problems or "plus forte" in problems
    assert result["courbe"]["colonnes"][0] == "temps" and result["courbe"]["valeurs_dbfs"]
    timeline = window.controller.project.timeline
    weak = next(c for c in timeline.clips if c.id == clips[0])
    before_weak = weak.volume_db
    music = next(c for c in timeline.clips if not timeline.is_video_track(c.track))
    before_music = music.volume_db
    fixed = ok(app, window, "fix_edit", {"actions": ["volumes"]})
    assert "voix égalisée" in fixed["message"]
    weak = next(c for c in timeline.clips if c.id == clips[0])
    music = next(c for c in timeline.clips if c.id == music.id)
    assert weak.volume_db > before_weak and music.volume_db < before_music - 6
    # Mesure périmée : il faut réécouter.
    again = ok(app, window, "fix_edit", {"actions": ["volumes"]})
    assert again.get("pas_fait")
    data = job_end(app, window, ok(app, window, "listen_audio"))
    gap = data["resultat"]["resume"]["ecart_voix_musique_db"]
    assert gap is not None and gap > 9


def test_cards_counter_list_and_intertitle(app, window, edit):
    timeline = window.controller.project.timeline
    before_titles = len(timeline.title_clips)
    data = ok(app, window, "add_card", {"kind": "intertitre", "time": 1, "text": "Pendant ce temps…",
                                        "subtitle": "à Rome"})
    assert data["annuler"].startswith("Claude : ")
    assert len(timeline.title_clips) == before_titles + 2
    base = next(c for c in timeline.clips if c.track == timeline.video_track_ids[0])
    blur = next(e for e in base.effects if e.kind == "flou")
    assert len(base.property_keyframes[blur.property_name]) >= 3
    veil = next(c for c in timeline.clips if c.id in data["clips"])
    titles = [t for t in timeline.title_clips if t.id in data["titres"]]
    order = list(timeline.video_track_ids)
    assert all(order.index(t.track) > order.index(veil.track) for t in titles)  # au-dessus du voile
    counter = ok(app, window, "add_card", {"kind": "compteur", "time": 6, "from": 0, "to": 1200,
                                           "suffix": " km", "text": "parcourus",
                                           "background": "aucun"})
    texts = [t.text for t in timeline.title_clips if t.id in counter["titres"]]
    assert texts[0] == "0 km" and "1 200 km" in texts
    listing = ok(app, window, "add_card", {"kind": "liste", "time": 10, "text": "Au programme",
                                           "lines": ["Le Colisée", "Trevi", "Les pâtes"],
                                           "background": "couleur"})
    starts = sorted(t.timeline_start_us for t in timeline.title_clips
                    if t.id in listing["titres"])
    assert len(starts) == 4 and starts[-1] > starts[1]            # lignes une par une
    chapter = ok(app, window, "add_card", {"kind": "chapitre", "time": 14.5, "duration": 1.4, "number": 2,
                                           "text": "Le retour"})
    assert any(m.name == "Le retour" for m in window.controller.project.markers)
    assert chapter["titres"]
    frame = call(app, window, "get_frame", {"time": 11.5, "width": 320})
    assert frame["ok"], frame
    # Une seule étape par carte.
    ok(app, window, "undo")
    assert not any(m.name == "Le retour" for m in window.controller.project.markers)


def test_make_version_short_keeps_original(app, window, edit):
    project = window.controller.project
    original = project.active_sequence_id
    data = ok(app, window, "make_version", {"format": "9:16", "keep": [2, 12]})
    assert project.active_sequence_id != original
    assert (project.settings.width, project.settings.height) == (1080, 1920)
    assert abs(project.timeline.duration_us - 10_000_000) < 100_000
    assert "9:16" in project.active_sequence.name and data["a_faire"]
    ok(app, window, "open_sequence", {"sequence": original})
    assert project.settings.width > project.settings.height
    assert project.timeline.duration_us >= 15_900_000


def test_translate_subtitles_with_claude_texts(app, window, edit):
    from cuvio.core.models import SubtitleCue

    project = window.controller.project
    project.subtitles = [SubtitleCue(start_us=0, end_us=1_500_000, text="Bonjour à tous"),
                         SubtitleCue(start_us=1_600_000, end_us=3_000_000, text="On part à Rome")]
    project.subtitle_language = "fr"
    ids = [c.id for c in project.subtitles]
    refused = call(app, window, "translate_subtitles", {
        "language": "en", "texts": [{"id": ids[0], "text": "Hello everyone"}]})
    assert not refused["ok"] and "partial" in refused["error"]
    ok(app, window, "translate_subtitles", {"language": "en", "texts": [
        {"id": ids[0], "text": "Hello everyone"}, {"id": ids[1], "text": "We're off to Rome"}]})
    texts = [c.text for c in sorted(project.subtitles, key=lambda c: c.start_us)]
    assert texts == ["Hello everyone", "We're off to Rome"]
    assert project.subtitles[0].start_us == 0 and project.subtitles[1].words


def test_publish_kit_writes_file_and_thumbnail(app, window, edit, tmp_path):
    window.controller.project_path = tmp_path / "Vlog Rome.cuvio.json"
    answer = call(app, window, "publish_kit", {
        "title": "3 jours à Rome", "description": "On a tout testé.",
        "hashtags": ["rome", "#vlog"], "chapters": [[0, "Arrivée"], [5, "Le Colisée"],
                                                    [11, "Retour"]],
        "thumbnail": {"time": 3, "text": "ROME EN 3 JOURS", "position": "bas"}})
    assert answer["ok"], answer
    data = json.loads(answer["content"][0]["text"])
    text = Path(data["fichier"]).read_text(encoding="utf-8")
    assert "3 jours à Rome" in text and "00:05 Le Colisée" in text and "#rome #vlog" in text
    thumb = Path(data["miniature"])
    assert thumb.is_file() and thumb.parent.name == "Publication"
    from PySide6.QtGui import QImage

    image = QImage(str(thumb))
    assert (image.width(), image.height()) == (1280, 720)
    assert answer["content"][1]["type"] == "image"
    window.controller.project_path = None


def test_styles_save_apply_and_learn(app, window, edit, tmp_path, monkeypatch):
    ok(app, window, "add_title", {"text": "Mon style", "start": 0, "preset": "builtin-gold"})
    saved = ok(app, window, "use_style", {"action": "save", "name": "Doré"})
    assert "Doré" in saved["message"]
    listing = ok(app, window, "use_style", {"action": "list"})
    assert any(s["nom"] == "Doré" for s in listing["mes_styles"])
    ok(app, window, "add_title", {"text": "Autre", "start": 5, "preset": "builtin-gaming-cyan"})
    ok(app, window, "use_style", {"action": "apply", "name": "Doré"})
    styles = {t.style.font_family for t in window.controller.project.timeline.title_clips}
    assert len(styles) == 1
    # Profil de montage appris sur un projet enregistré.
    path = tmp_path / "ancien.cuvio.json"
    window.controller.save_project(path)
    from cuvio.services import recent_projects

    monkeypatch.setattr(recent_projects, "recent_projects", lambda **_k: [path])
    data = job_end(app, window, ok(app, window, "use_style", {"action": "learn"}))
    profile = data["resultat"]["profil"]
    assert profile["plan_moyen_s"] > 0 and "polices" in profile


def test_fix_edit_closes_gaps_and_bars(app, window, edit):
    media, clips = edit
    timeline = window.controller.project.timeline
    ok(app, window, "edit_clips", {"changes": [{"clip_id": clips[1], "start": 9.5}]})
    placed = ok(app, window, "assemble", {"segments": [{"media_id": media["vertical.mp4"]}]})
    # Cuvio pose tout seul un fond flou : on le retire pour avoir des bandes noires.
    ok(app, window, "clip_effects", {"clip_id": placed["clips"][0]["clip_id"],
                                     "effect": "fond_flou", "remove": True})
    from cuvio.claude_connector.finishing import black_gaps

    assert black_gaps(timeline)
    review = ok(app, window, "review_edit")
    fixes = " ".join(p["corriger"] for p in review["problemes"])
    assert "fix_edit" in fixes
    data = ok(app, window, "fix_edit", {"actions": ["trous", "bandes_noires"]})
    assert "trou" in data["message"] and "bandes noires" in data["message"]
    assert not black_gaps(timeline)
    from cuvio.claude_connector.review import letterboxed

    settings = window.controller.project.settings
    assert not any(letterboxed(c, window.controller.project.media.get(c.media_id),
                               settings.width, settings.height) for c in timeline.clips)


def test_v0187_cle_pixabay_integree(monkeypatch):
    from PySide6.QtCore import QSettings

    from cuvio.claude_connector import web_visuals as wv

    monkeypatch.delenv("CUVIO_PIXABAY_KEY", raising=False)
    monkeypatch.delenv("CUVIO_PEXELS_KEY", raising=False)
    empty = QSettings("CuvioTest", "v0187-vide")
    empty.clear()
    keys = wv.stored_keys(empty)
    assert keys.get("pixabay") and "pexels" not in keys
    empty.setValue(wv.SETTING_PIXABAY, "ma-cle")
    assert wv.stored_keys(empty)["pixabay"] == "ma-cle"
    monkeypatch.setenv("CUVIO_PIXABAY_KEY", "env-cle")
    assert wv.stored_keys(empty)["pixabay"] == "env-cle"
    empty.clear()
