"""V0.18.8 : retours de Claude après son test de la V0.18.7 (vlog et réel « Star Wars »).

Coupes qui échouaient sans dire pourquoi, séquence active confondue, format choisi
par le premier plan, effets qui débordaient, preset de titre oublié, relecture qui
radote, gain de voix bloqué à +6 dB, et ce qui lui manquait : sons et musiques
d'internet (Freesound, Openverse), aperçu en mouvement, export direct, réel des
meilleurs moments. Aucun accès réseau : les banques sont simulées."""
import base64
import io
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_claude_v0186 import (  # noqa: E402,F401
    _ff,
    _wait,
    app,
    call,
    job_end,
    ok,
    rush,
    window,
)

FREESOUND = {"results": [
    {"id": 101, "name": "Whoosh fast.wav", "username": "Kenny", "duration": 1.2,
     "license": "http://creativecommons.org/publicdomain/zero/1.0/",
     "previews": {"preview-hq-mp3": "https://fs/101.mp3"}, "tags": ["whoosh", "swish"],
     "url": "https://freesound.org/s/101/", "description": "fast whoosh"},
    {"id": 102, "name": "NC laugh", "username": "Zed", "duration": 2.0,
     "license": "http://creativecommons.org/licenses/by-nc/4.0/",
     "previews": {"preview-hq-mp3": "https://fs/102.mp3"}, "tags": ["laugh"]},
    {"id": 103, "name": "Crowd laugh", "username": "Ann", "duration": 3.0,
     "license": "https://creativecommons.org/licenses/by/4.0/",
     "previews": {"preview-hq-mp3": "https://fs/103.mp3"}, "tags": ["laugh", "crowd"],
     "url": "https://freesound.org/s/103/"},
]}
OPENVERSE_AUDIO = {"results": [
    {"id": "m1", "title": "Chill lofi", "creator": "Jam", "license": "by", "license_version": "3.0",
     "url": "https://jamendo/m1.mp3", "foreign_landing_url": "https://jamendo/m1",
     "duration": 45000, "source": "jamendo", "genres": ["lofi"], "tags": [{"name": "chill"}]},
]}


class Stream(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_a):
        self.close()


@pytest.fixture()
def media(app, window, rush):
    window.controller.new_project()
    folder = rush
    if not (folder / "long_vertical.mp4").exists():
        _ff("-f", "lavfi", "-i", "testsrc=s=180x320:d=10:r=25", "-f", "lavfi", "-i",
            "aevalsrc=0.2*sin(2*PI*300*t):d=10", "-shortest", "-pix_fmt", "yuv420p",
            str(folder / "long_vertical.mp4"))
        _ff("-f", "lavfi", "-i", "aevalsrc=0.3*sin(2*PI*880*t):d=1.5", str(folder / "son.mp3"))
    return {m["nom"]: m["id"] for m in ok(app, window, "import_media",
                                             {"paths": [str(folder)]})["medias"]}


def _clips(window):
    timeline = window.controller.project.timeline
    return sorted((c for c in timeline.clips if c.track == timeline.video_track_ids[0]),
                  key=lambda c: c.timeline_start_us)


def test_new_tools_listed(app, window):
    from cuvio.claude_connector.mcp_server import INSTRUCTIONS, SERVER_VERSION, TOOLS
    from cuvio.ui.claude_link import ACTIVITY_LABELS

    new = {"search_audio", "add_audio", "manage_sequence", "preview_range", "make_highlights"}
    names = {t["name"] for t in TOOLS}
    assert new <= names and new <= set(window.claude_link.tools.handlers)
    assert new <= set(ACTIVITY_LABELS)
    assert SERVER_VERSION.startswith(("0.18", "0.19", "0.20", "0.21", "0.22", "0.23", "0.24", "1.0", "1.1", "1.2", "1.3", "1.4", "1.5", "1.6", "1.7", "1.8", "1.9", "1.10", "1.11", "1.12", "1.13"))
    assert "VERS LE BAS" in INSTRUCTIONS
    manual = str(ok(app, window, "get_manual"))
    for name in ("search_audio", "make_highlights", "preview_range", "manage_sequence"):
        assert name in manual
    assert window.commands.registry.get("claude.export_direct") is not None


def test_format_follows_majority_or_request(app, window, media):
    data = ok(app, window, "assemble", {"segments": [
        {"media_id": media["faible.mp4"], "start": 0, "end": 2},       # paysage, court
        {"media_id": media["long_vertical.mp4"], "start": 0, "end": 8},  # vertical, long
    ]})
    settings = window.controller.project.settings
    assert settings.height > settings.width                       # majorité verticale
    assert "9:16" in data["format_choisi"] and data["attention"]
    assert data["sequence_active"]
    ok(app, window, "new_sequence", {"name": "Vlog 16:9"})
    data = ok(app, window, "assemble", {"format": "16:9", "segments": [
        {"media_id": media["long_vertical.mp4"], "start": 0, "end": 8}]})
    settings = window.controller.project.settings
    assert settings.width > settings.height and data["sequence_active"] == "Vlog 16:9"


def test_cut_near_clip_edge_and_delete_everywhere(app, window, media):
    ok(app, window, "assemble", {"segments": [
        {"media_id": media["faible.mp4"], "start": 0, "end": 4},
        {"media_id": media["forte.mp4"], "start": 0, "end": 4},
        {"media_id": media["faible.mp4"], "start": 4, "end": 8}]})
    ok(app, window, "add_sound", {"path": str(Path(window.controller.project.media[
        media["son.mp3"]].source_path)), "time": 4.5})
    # Bord à 0,02 s de la fin du 1er plan : calé dessus, pas de bout minuscule.
    data = ok(app, window, "cut_ranges", {"ranges": [[3.98, 5.0]]})
    assert data["bords_ajustes"]
    assert abs(data["duree_montage"] - 11.0) < 0.06
    second = _clips(window)[1]
    data = ok(app, window, "delete_clips", {"clip_ids": [second.id], "everywhere": True})
    assert abs(data["duree_montage"] - (11.0 - second.duration_us / 1e6)) < 0.06
    timeline = window.controller.project.timeline
    assert all(not (second.timeline_start_us <= c.timeline_start_us < second.timeline_end_us)
               or c.timeline_start_us == second.timeline_start_us for c in timeline.clips)


def test_overlap_error_names_clips():
    from cuvio.core.models.timeline import Timeline, TimelineClip
    from cuvio.engines.timeline_engine import TimelineEngine, TimelineError

    timeline = Timeline()
    a = TimelineClip(id="clip-a", media_id="m", timeline_start_us=0, source_in_us=0, source_out_us=2_000_000)
    b = TimelineClip(id="clip-b", media_id="m", timeline_start_us=1_000_000, source_in_us=0,
                     source_out_us=2_000_000)
    timeline.clips = [a, b]
    engine = TimelineEngine(timeline)
    with pytest.raises(TimelineError) as error:
        engine.validate()
    assert a.id in str(error.value) and b.id in str(error.value) and "V1" in str(error.value)


def test_effect_stops_at_clip_end_and_title_preset_inherited(app, window, media):
    ok(app, window, "assemble", {"segments": [
        {"media_id": media["faible.mp4"], "start": 0, "end": 3},
        {"media_id": media["forte.mp4"], "start": 0, "end": 3}]})
    ok(app, window, "apply_effect", {"effect": "punch_in", "time": 2.6, "duration": 2.0})
    first, second = _clips(window)[:2]
    assert first.applied_recipes and not second.applied_recipes
    from cuvio.core.title_presets import builtin_title_presets

    preset = builtin_title_presets()[1]
    data = ok(app, window, "add_title", {"preset": preset.id, "items": [
        {"text": "UN", "start": 0.5}, {"text": "DEUX", "start": 2.0}]})
    titles = window.controller.project.timeline.title_clips
    wanted = preset.normalized_style()
    for title_id in data["title_ids"]:
        title = next(t for t in titles if t.id == title_id)
        assert title.style.font_family == wanted["font_family"] == "Manrope"
    # Le dernier preset reste le défaut.
    data = ok(app, window, "add_title", {"text": "TROIS", "start": 4.0})
    assert window.claude_link.tools.editor.last_title_preset == preset.id


def test_sequences_managed_and_named(app, window, media):
    ok(app, window, "assemble", {"segments": [{"media_id": media["faible.mp4"], "end": 4}]})
    project = window.controller.project
    vlog = project.active_sequence.name
    ok(app, window, "manage_sequence", {"action": "rename", "sequence": vlog, "name": "Vlog"})
    ok(app, window, "new_sequence", {"name": "Réel brouillon"})
    data = ok(app, window, "make_version", {"sequence": "Vlog", "format": "9:16"})
    assert data["copie_de"] == "Vlog"
    names = [s["nom"] for s in ok(app, window, "manage_sequence")["sequences"]]
    assert "Réel brouillon" in names
    ok(app, window, "manage_sequence", {"action": "delete", "sequence": "Réel brouillon"})
    names = [s["nom"] for s in ok(app, window, "manage_sequence")["sequences"]]
    assert "Réel brouillon" not in names


def test_publish_kit_sequence_and_no_duplicate_chapters(app, window, media, tmp_path):
    ok(app, window, "assemble", {"segments": [{"media_id": media["faible.mp4"], "end": 8}]})
    project = window.controller.project
    ok(app, window, "manage_sequence", {"action": "rename", "name": "Vlog"})
    ok(app, window, "new_sequence", {"name": "Autre"})
    window.controller.project_path = tmp_path / "p.cuvio.json"
    data = ok(app, window, "publish_kit", {"sequence": "Vlog", "title": "Test",
                                           "chapters": [[0, "Intro"], [4, "Suite"]]})
    assert data["sequence"] == "Vlog" and project.active_sequence.name == "Vlog"
    data = ok(app, window, "publish_kit", {"title": "Test",
                                           "chapters": [[0.3, "Intro bis"], [6, "Suite"]]})
    assert len(project.markers) == 2 and len(data["chapitres_deja_la"]) == 2


def test_review_ignore_and_calm(app, window, media):
    ok(app, window, "assemble", {"segments": [
        {"media_id": media["faible.mp4"], "end": 8}, {"media_id": media["forte.mp4"], "end": 8}]})
    data = ok(app, window, "review_edit")
    kinds = {p["type"] for p in data["problemes"]}
    assert "musique" in kinds and "ignorer" in data
    data = ok(app, window, "review_edit", {"ignore": ["musique", "rushs"]})
    assert not {p["type"] for p in data["problemes"]} & {"musique", "rushs"}
    reply = ok(app, window, "split", {"time": 3.0})
    assert not any(item.startswith("musique") for item in reply.get("pas_encore_fait", []))
    ok(app, window, "review_edit")
    reply = ok(app, window, "split", {"time": 5.0})
    assert "pas_encore_fait" not in reply                          # après 3 tours : calme
    assert "type inconnu" in call(app, window, "review_edit", {"ignore": ["xyz"]})["error"]


def test_volume_beyond_six_db_uses_voice_gain(app, window, media):
    data = ok(app, window, "assemble", {"segments": [{"media_id": media["faible.mp4"], "end": 8}]})
    clip_id = data["clips"][0]["clip_id"]
    finishing = window.claude_link.tools.finishing
    done = finishing._fix_volumes({"voix": {clip_id: -40.0}, "musique": {}})
    clip = next(c for c in window.controller.project.timeline.clips if c.id == clip_id)
    assert clip.volume_db == pytest.approx(6.0)
    assert clip.voice_enhancement_enabled and clip.voice_settings["gain_db"] > 10
    assert not clip.voice_settings["denoise"]
    assert any("gain de voix" in line for line in done)


def test_search_and_add_web_audio(app, window, media, rush):
    ok(app, window, "assemble", {"segments": [{"media_id": media["faible.mp4"], "end": 8}]})
    audio = window.claude_link.tools.web_audio
    seen = []
    audio.fetch_json = lambda url, **_: seen.append(url) or (
        FREESOUND if "freesound" in url else OPENVERSE_AUDIO)
    mp3 = (rush / "son.mp3").read_bytes()
    audio.fetch_stream = lambda request: Stream(mp3)
    data = ok(app, window, "search_audio", {"query": "laugh", "kind": "son"})
    ids = [r["audio_id"] for r in data["resultats"]]
    assert "fs:101" in ids and "fs:103" in ids and "fs:102" not in ids   # NC écarté
    assert "token=" in seen[0] and "duration%3A%5B0+TO+12%5D" in seen[0]
    window.controller.project_path = None
    timeline = window.controller.project.timeline
    before = len(timeline.clips)
    state = job_end(app, window, ok(app, window, "add_audio", {"audio_id": "fs:103", "time": 2.0}))
    assert state["etat"] == "fini", state
    assert len(timeline.clips) == before + 1
    assert "Ann" in state["resultat"]["credit"]
    data = ok(app, window, "search_audio", {"query": "lofi", "kind": "musique",
                                            "source": "openverse"})
    assert data["resultats"][0]["audio_id"] == "ova:m1"
    from cuvio.claude_connector.web_visuals import project_credits

    assert any("Ann" in line for line in project_credits(window.controller.project))


def test_preview_range_and_subtitle_add(app, window, media):
    ok(app, window, "assemble", {"segments": [
        {"media_id": media["faible.mp4"], "end": 3}, {"media_id": media["forte.mp4"], "end": 3}]})
    ok(app, window, "edit_subtitles", {"add": [{"start": 1.0, "end": 2.5, "text": "Waouh !"}]})
    answer = call(app, window, "preview_range", {"start": 1.5, "duration": 3, "frames": 6})
    assert answer["ok"], answer
    text = json.loads(answer["content"][0]["text"])
    assert text["images"] == 6
    assert any("Waouh" in line for line in text["ce_qui_se_passe"])
    assert any("commence" in line for line in text["ce_qui_se_passe"])
    assert answer["content"][1]["mimeType"] == "image/jpeg"
    base64.b64decode(answer["content"][1]["data"])
    gaps = window.claude_link.tools.editor.subtitle_gaps(minimum_s=2.0)
    assert gaps and gaps[0][0] >= 2.4


def test_make_highlights_auto_and_ranges(app, window, media):
    ok(app, window, "assemble", {"segments": [
        {"media_id": media["faible.mp4"], "end": 8}, {"media_id": media["forte.mp4"], "end": 8}]})
    project = window.controller.project
    ok(app, window, "manage_sequence", {"action": "rename", "name": "Vlog"})
    ok(app, window, "edit_subtitles", {"add": [
        {"start": 1.0, "end": 3.0, "text": "Bon, on commence."},
        {"start": 5.0, "end": 7.0, "text": "Waouh c'est incroyable !"},
        {"start": 9.0, "end": 11.0, "text": "Ensuite on parle."},
        {"start": 12.0, "end": 14.5, "text": "Non mais sérieux ?"}]})
    data = ok(app, window, "make_highlights", {"duration": 6, "format": "9:16"})
    assert data["copie_de"] == "Vlog" and project.active_sequence.name != "Vlog"
    said = " ".join(m["dit"] or "" for m in data["moments"])
    assert "Waouh" in said and "Ensuite" not in said
    assert project.timeline.duration_us < 9_000_000
    assert project.settings.height > project.settings.width
    data = ok(app, window, "make_highlights", {"sequence": "Vlog", "ranges": [[1, 3], [12, 14]],
                                               "format": "garder", "name": "Mes choix"})
    assert abs(project.timeline.duration_us / 1e6 - 4.0) < 0.1
    assert project.active_sequence.name == "Mes choix"


def test_add_visual_is_one_undo_step(app, window, media, rush):
    from test_claude_v0186 import OPENVERSE

    ok(app, window, "assemble", {"segments": [{"media_id": media["faible.mp4"], "end": 8}]})
    web = window.claude_link.tools.web
    png = (rush / "web.png").read_bytes()
    web.fetch_json = lambda url, **_: OPENVERSE
    web.fetch = lambda url, **_: png
    web.fetch_stream = lambda request: Stream(png)
    assert call(app, window, "search_visuals", {"query": "x", "source": "openverse"})["ok"]
    window.controller.project_path = None
    media_before = len(window.controller.project.media)
    job_end(app, window, ok(app, window, "add_visual", {"visual_id": "ov:a3", "time": 1.0}))
    assert len(window.controller.project.media) == media_before + 1
    ok(app, window, "undo")
    assert len(window.controller.project.media) == media_before    # un seul Ctrl+Z


def test_export_direct_never_overwrites(app, window, media, tmp_path):
    ok(app, window, "assemble", {"segments": [{"media_id": media["faible.mp4"], "end": 2}]})
    target = tmp_path / "sortie.mp4"
    target.write_bytes(b"deja la")
    queued = []
    queue = window.export_queue
    original = queue.add
    queue.add = lambda job, **kw: queued.append(job) or job
    try:
        data = ok(app, window, "export_video", {"path": str(target)})
    finally:
        queue.add = original
    assert data["renomme"].endswith("sortie (2).mp4")
    assert queued and str(queued[0].output).endswith("sortie (2).mp4")
    assert target.read_bytes() == b"deja la"


def test_fourteen_editing_styles(app, window, media):
    from cuvio.claude_connector.guide import STYLES
    from cuvio.claude_connector.review import LIMITS

    assert len(STYLES) == 14 and set(STYLES) == set(LIMITS)
    keys = {"nom", "rythme", "zooms", "sons", "memes_video", "titres", "couleur", "vitesse",
            "musique", "sous_titres", "structure"}
    for name, style in STYLES.items():
        assert set(style) == keys, name
    ok(app, window, "assemble", {"segments": [{"media_id": media["faible.mp4"], "end": 8}]})
    guide = ok(app, window, "get_editing_guide", {"style": "meme_humour"})
    assert "Humour" in guide["style"]["nom"] and guide["attention"] is None
    assert len(guide["styles_possibles"]) == 14
    unknown = ok(app, window, "get_editing_guide", {"style": "inconnu"})
    assert "inconnu" in unknown["attention"]
    for name in STYLES:
        assert ok(app, window, "review_edit", {"style": name})["stats"]["style"] == name
