"""V0.18.13 : sons en ligne dans l'onglet Sons (sans Claude) et expertise de montage
(expert_review)."""

import io
import os
import subprocess
import tempfile
import time
import urllib.error

import pytest


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _wait(app, predicate, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return False


# -- recherche commune --------------------------------------------------------------------


def test_english_query():
    from cuvio.ui.online_sounds_widget import english_query

    assert english_query("Applaudissements de la foule") == "applause crowd"
    assert english_query("porte qui claque") == "door slam"
    assert english_query("whoosh") == "whoosh"


def _openverse(url):
    if "freesound" in url:
        raise urllib.error.HTTPError(url, 401, "x", {}, io.BytesIO(b'{"detail":"Invalid token"}'))
    return {"results": [
        {"id": "a1", "title": "Big applause", "creator": "Ana", "license": "by",
         "license_version": "4.0", "url": "https://x/a1.mp3", "duration": 3200,
         "foreign_landing_url": "https://x/a1", "source": "freesound"},
        {"id": "a2", "title": "Interdit", "creator": "Bob", "license": "by-nc",
         "license_version": "4.0", "url": "https://x/a2.mp3", "duration": 2000},
    ]}


def test_search_banks_skips_refused_bank_and_bad_licenses():
    from cuvio.claude_connector import web_audio

    found, errors = web_audio.search_banks("applause", kind="son", limit=10,
                                           keys={"freesound": "mauvaise"},
                                           get_json=_openverse)
    assert [s.title for s in found] == ["Big applause"]          # pas de NC
    assert errors and "freesound" in errors[0]
    assert web_audio.bank_order("musique", {})[0] == "openverse"


# -- onglet Sons : 🌐 En ligne ----------------------------------------------------------------


class _Preview:
    def __init__(self):
        self.current_path = ""
        self.played = []

    def play(self, path):
        self.current_path = path
        self.played.append(path)

    def stop(self):
        self.current_path = ""


def test_sound_tab_online_search_listen_download(app, tmp_path):
    from cuvio.services.sound_library import SoundLibrary
    from cuvio.ui.sound_library_widget import SoundLibraryWidget
    from PySide6.QtCore import QSettings

    settings = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    library = SoundLibrary(user_folder=tmp_path / "Ma bibliotheque", data_dir=tmp_path / "data")
    widget = SoundLibraryWidget(library, settings=settings)
    widget.preview = _Preview()
    widget.online.fetch_json = _openverse

    class _Answer(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    widget.online.fetch_stream = lambda request: _Answer(b"ID3fake-mp3-data")
    placed = []
    widget.filesAddRequested.connect(placed.append)

    widget.set_online(True)
    assert widget.stack.currentWidget() is widget.online and widget.bottom_bar.isHidden()
    widget.search_edit.setText("applaudissements")
    widget._return_pressed()                              # Entrée : cherche
    assert _wait(app, lambda: widget.online.sounds)
    assert widget.online.last_query == "applause"
    assert "1 résultat" in widget.online.info.text() and "freesound" in widget.online.info.text()
    widget.online.toggle_play()                            # ▶ : l'adresse passe à FFmpeg
    assert widget.preview.played == ["https://x/a1.mp3"]
    widget._return_pressed()                               # Entrée de nouveau : pose
    assert _wait(app, lambda: placed)
    path = placed[0][0]
    assert os.path.isfile(path) and os.path.basename(os.path.dirname(path)) == "En ligne"
    assert os.path.isfile(path + ".credit.json")
    assert "Crédit à mettre" in widget.online.info.text()
    widget.set_online(False)
    assert widget.stack.currentWidget() is widget.list and not widget.bottom_bar.isHidden()


# -- expertise de montage -----------------------------------------------------------------------


def _report(media_id, seconds, *, motion, loudness, phrases):
    from cuvio.claude_connector.analysis import RushReport

    return RushReport(media_id, media_id, float(seconds), motion=motion, interest=motion,
                      faces=[0.8] * seconds, visual_done=True, loudness=loudness,
                      speech={"langue": "fr", "phrases": phrases})


def _project():
    from cuvio.core.models import MediaAsset, Project
    from cuvio.core.models import TimelineClip as Clip

    project = Project(name="Essai")
    for mid in ("face", "rue"):
        project.media[mid] = MediaAsset(id=mid, source_path=f"/x/{mid}.mp4", filename=f"{mid}.mp4",
                                        duration_us=20_000_000, width=1080, height=1920,
                                        fps_numerator=25, has_audio=True)
    timeline = project.timeline
    v1 = timeline.video_track_ids[0]
    timeline.clips.append(Clip(id="c1", media_id="face", timeline_start_us=0,
                               source_in_us=0, source_out_us=10_000_000, track=v1))
    timeline.clips.append(Clip(id="c2", media_id="rue", timeline_start_us=10_000_000,
                               source_in_us=0, source_out_us=4_000_000, track=v1))
    return project


def _reports():
    # face caméra : immobile, phrases séparées par des blancs ; un rire fort à 6 s
    face = _report("face", 20, motion=[0.03] * 20,
                   loudness=[0.1] * 6 + [0.3] + [0.1] * 13,
                   phrases=[{"debut": 1.6, "fin": 3.0, "texte": "Aujourd'hui grande surprise",
                             "mots": [["Aujourd'hui", 1.6, 2.2], ["grande", 2.2, 2.6],
                                      ["surprise", 2.6, 3.0]]},
                            {"debut": 4.2, "fin": 6.4, "texte": "regardez cette incroyable vue",
                             "mots": [["regardez", 4.2, 4.8], ["cette", 4.8, 5.1],
                                      ["incroyable", 5.1, 5.9], ["vue", 5.9, 6.4]]},
                            {"debut": 8.0, "fin": 9.6, "texte": "on y va",
                             "mots": [["on", 8.0, 8.3], ["y", 8.3, 8.5], ["va", 8.5, 9.6]]}])
    rue = _report("rue", 20, motion=[0.7, 0.4, 0.8, 0.3] + [0.2] * 16,
                  loudness=[0.05] * 20, phrases=[])
    return {"face": face, "rue": rue}


def test_diagnose_whole_edit_finds_causes_and_ready_calls():
    from cuvio.claude_connector.expertise import diagnose

    data = diagnose(_project(), _reports(), style="vlog_fun",
                    feedback="pas assez dynamique")
    assert data["avis_recu"] == "pas assez dynamique"
    notes = data["notes_sur_10"]
    assert set(notes) >= {"rythme", "image", "son", "accroche", "habillage", "global"}
    assert notes["global"] < 7
    assert any("blancs entre les phrases" in c for c in data["causes"])
    assert any("accroche" in c for c in data["causes"])
    options = {o["type"]: o for o in data["options"]}
    cut = options["resserrer"]["appel"]
    assert cut["outil"] == "cut_ranges"
    assert [1.0, 1.5] not in cut["params"]["ranges"]
    assert any(abs(a - 3.08) < 0.01 and abs(b - 4.12) < 0.01 for a, b in cut["params"]["ranges"])
    assert [0.0, 1.5] in cut["params"]["ranges"]            # début muet : une seule fois
    assert "appel" not in options["accroche"] and "resserrer" in options["accroche"]["quoi"]
    static = options["plans_figes"]["appel"]
    assert static["outil"] == "apply_effect" and static["params"]["items"][0]["effect"] == "punch_in"
    assert options["plans_figes"]["temps"] == 6.5          # sur le rire
    assert options["sons"]["appel"]["ensuite"]["params"]["items"][0]["time"] == 9.85
    assert "musique" in options
    assert "reactions" not in options                     # le rire a déjà son zoom
    assert data["options"][0]["priorite"] == "forte" and data["options"][0]["rang"] == 1
    assert len(data["par_seconde"]["energie"]) == 14
    assert data["par_seconde"]["parole"].startswith("0110111")
    assert data["principes"] and "comment_repondre" in data


def test_diagnose_one_clip_and_goal():
    from cuvio.claude_connector.expertise import diagnose

    data = diagnose(_project(), _reports(), clip_id="c1", goal="emotion")
    assert data["cible"]["clip_id"] == "c1" and data["intervalle"] == [0.0, 10.0]
    assert "accroche" not in data["notes_sur_10"]
    kinds = [o["type"] for o in data["options"]]
    assert "plans_figes" in kinds and "musique" not in kinds   # un clip : pas de musique
    figes = next(o for o in data["options"] if o["type"] == "plans_figes")
    assert figes["appel"]["outil"] == "animate_clip"       # émotion : poussée lente
    keys = figes["appel"]["params"]["items"][0]["keyframes"]
    assert keys[0]["scale"] == 100 and keys[-1]["scale"] == 110
    assert any("punch_in" in alt for alt in figes["autres_options"])
    dyn = diagnose(_project(), _reports(), clip_id="c1")
    figes = next(o for o in dyn["options"] if o["type"] == "plans_figes")
    assert any("animate_clip" in alt for alt in figes["autres_options"])
    with pytest.raises(ValueError):
        diagnose(_project(), _reports(), clip_id="inconnu")


@pytest.fixture(scope="module")
def window(app):
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cd01813-")
    os.environ["CUVIO_NO_TOUR"] = "1"
    from cuvio.ui.main_window import MainWindow

    MainWindow._offer_recovery = lambda self: None
    win = MainWindow()
    app.processEvents()
    yield win
    win.controller._set_dirty(False)
    win.claude_link.shutdown()
    win.close()
    win.deleteLater()
    app.processEvents()


def _call(app, window, method, params=None, timeout=120):
    answers = []
    window.claude_link.tools(method, params or {}, answers.append)
    assert _wait(app, lambda: answers, timeout), method
    return answers[0]


def test_expert_review_tool_on_real_rushes(app, window, tmp_path):
    from cuvio.claude_connector.mcp_server import INSTRUCTIONS, TOOLS

    assert "expert_review" in {t["name"] for t in TOOLS} and "expert_review" in INSTRUCTIONS
    rush = tmp_path / "parle.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=gray:s=320x180:d=8:r=25", "-f", "lavfi", "-i",
                    "aevalsrc='if(lt(mod(t,2),1),0.5*sin(2*PI*300*t),0)':d=8", "-shortest",
                    "-pix_fmt", "yuv420p", str(rush)], check=True)
    window.controller.new_project()
    answer = _call(app, window, "import_media", {"paths": [str(rush)]})
    media_id = answer["data"]["medias"][0]["id"]
    answer = _call(app, window, "assemble", {"segments": [
        {"media_id": media_id, "start": 0, "end": 8}]})
    assert answer["ok"], answer
    answer = _call(app, window, "expert_review", {"feedback": "pas assez dynamique"})
    assert answer["ok"], answer
    data = answer["data"]
    end = time.time() + 120
    while data.get("etat") == "en_cours" and time.time() < end:
        data = _call(app, window, "get_job", {"job_id": data["job_id"], "wait": 5})["data"]
    assert data["etat"] == "fini", data
    result = data["resultat"]
    assert result["mesures"]["image_analysee"] and result["par_seconde"]["volume"]
    assert any(o["type"] == "plans_figes" for o in result["options"])   # image grise immobile
    bad = _call(app, window, "expert_review", {"goal": "nimporte"})
    assert not bad["ok"] and "goal" in bad["error"]
    # l'onglet Sons s'ouvre en mode en ligne depuis le menu Claude
    window.claude_link.show_online_sounds()
    assert window.sound_widget.online_mode
    window.sound_widget.set_online(False)
