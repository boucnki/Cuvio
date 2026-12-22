"""V1.12.0 : carte d'ennui et « Copier le style d'une vidéo »."""

import os
import subprocess
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
FONT = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def window(app):
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cd1120-")
    os.environ["CUVIO_NO_TOUR"] = "1"
    os.environ["CUVIO_USER_STYLES"] = str(Path(tempfile.mkdtemp(prefix="cd1120s-")) / "s.json")
    from PySide6.QtWidgets import QMessageBox

    from cuvio.ui.main_window import MainWindow

    MainWindow._offer_recovery = lambda self: None
    QMessageBox.critical = staticmethod(lambda *args, **kwargs: None)
    win = MainWindow()
    win._quiet_dialogs = True
    app.processEvents()
    yield win
    win.controller._set_dirty(False)
    win.claude_link.shutdown()
    win.close()
    win.deleteLater()
    app.processEvents()


def _wait(app, predicate, timeout=60.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return False


def _worker():
    return SimpleNamespace(stop=False, progressed=SimpleNamespace(emit=lambda *_a: None))


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    folder = tmp_path_factory.mktemp("rushs1120")
    # « face caméra » : image presque fixe, voix (bips) avec un long blanc de 6 à 8,5 s
    voice = "if(lt(t,6)+gt(t,8.5),if(lt(mod(t,1.5),1.2),1,0),0)"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=0x806040:s=320x568:r=25:d=24,noise=alls=3:allf=t", "-f", "lavfi",
                    "-i", "sine=f=220:d=24", "-filter_complex",
                    f"[1]volume='{voice}':eval=frame[a]", "-map", "0:v", "-map", "[a]",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", str(folder / "face.mp4")], check=True)
    # référence : coupes, fondu au noir, fondu enchaîné, sous-titres jaunes
    size = "s=540x960:r=25"
    text = ""
    if FONT.exists():
        text = (f",drawtext=fontfile={FONT}:fontsize=60:fontcolor=yellow:borderw=4:"
                "x=(w-tw)/2:y=h*0.68:text='SALUT %{eif\\:floor(t*0.5)\\:d}'")
    graph = ("[0][1]concat=n=2[a];[a][2]concat=n=2[b];[b]fade=t=out:st=3.9:d=0.4[b2];"
             "[3]fade=t=in:d=0.4[c];[b2][c]concat=n=2,settb=1/25,fps=25[d];"
             "[4]settb=1/25,fps=25[e4];[d][e4]xfade=transition=fade:duration=0.6:offset=5.6[e];"
             "[e][5]concat=n=2[f];[f][6]concat=n=2" + text + "[v];"
             "[7]volume='if(lt(mod(t\\,2.0)\\,1.6)\\,1\\,0)':eval=frame[aa]")
    subprocess.run(["ffmpeg", "-y", "-v", "error",
                    "-f", "lavfi", "-i", f"testsrc2={size}:d=1.6",
                    "-f", "lavfi", "-i", f"smptehdbars={size}:d=1.2",
                    "-f", "lavfi", "-i", f"rgbtestsrc={size}:d=1.5",
                    "-f", "lavfi", "-i", f"testsrc={size}:d=2.0",
                    "-f", "lavfi", "-i", f"yuvtestsrc={size}:d=2.0",
                    "-f", "lavfi", "-i", f"pal100bars={size}:d=2.4",
                    "-f", "lavfi", "-i", f"smptebars={size}:d=1.4",
                    "-f", "lavfi", "-i", "sine=f=300:d=12",
                    "-filter_complex", graph, "-map", "[v]", "-map", "[aa]",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    str(folder / "ref.mp4")], check=True)
    return folder


def _load(app, window, path):
    controller = window.controller
    controller.new_project()
    controller.import_media([str(path)])
    assert _wait(app, lambda: len(controller.project.media) == 1)
    controller.add_media_to_timeline(next(iter(controller.project.media)))
    assert _wait(app, lambda: controller.project.timeline.clips)
    return controller


# -- carte d'ennui : calcul pur --------------------------------------------------------------


def _signals(seconds=20, silent=(), motion=0.03):
    from cuvio.services.highlights import Signals

    levels = np.full(seconds * 10, -20.0, np.float32)
    levels += np.tile(np.array([0, -6, 2, -3, 1], np.float32), seconds * 2)
    for a, b in silent:
        levels[int(a * 10):int(b * 10)] = -70.0
    return Signals(duration_us=seconds * 1_000_000, levels=levels,
                   motion=np.full(seconds, motion, np.float32))


def test_dead_air_static_shot_and_hesitations():
    from cuvio.services import attention_map as am

    signals = _signals(20, silent=[(6.0, 8.5)])
    words = [am.Word("je", 1_000_000, 1_200_000), am.Word("je", 1_300_000, 1_500_000),
             am.Word("pense", 1_600_000, 2_000_000), am.Word("euh", 2_200_000, 2_600_000),
             am.Word("que", 2_700_000, 2_900_000)]
    report = am.analyze(signals, changes_us=[0], events_us=[], words=words)
    kinds = {z.kind: z for z in report.zones}
    assert {"blanc", "plan_fige", "hesitations"} <= set(kinds)
    blank = kinds["blanc"]
    assert blank.level == "rouge" and blank.fix == "couper"
    (a, b), = blank.cut_ranges
    assert abs(a - 6_150_000) <= 100_000 and abs(b - 8_350_000) <= 100_000
    hes = kinds["hesitations"]
    assert hes.cut_ranges[0][0] == 1_000_000 and len(hes.cut_ranges) == 2
    static = kinds["plan_fige"]
    assert static.fix == "zoom" and static.split_us is not None
    # les faux changements de plan (toutes les ~5 s) ne tombent pas dans le blanc coupé
    assert len(static.splits) >= 2
    assert not any(a - 100_000 <= t <= b + 100_000 for t in static.splits)
    assert report.score < 80
    assert report.to_dict()["zones"]


def test_cut_inside_a_rush_is_a_change():
    from cuvio.services import attention_map as am

    signals = _signals(20)
    signals.motion[8] = 0.8                       # coupe dans la vidéo elle-même
    report = am.analyze(signals, changes_us=[0], events_us=[], words=[])
    static = [z for z in report.zones if z.kind == "plan_fige"]
    assert static and all(z.start_us >= 8_500_000 + 4_000_000 or z.end_us <= 8_600_000
                          for z in static)


def test_lively_edit_scores_well():
    from cuvio.services import attention_map as am

    signals = _signals(20, motion=0.5)
    cuts = list(range(0, 20_000_000, 2_000_000))
    report = am.analyze(signals, changes_us=cuts, events_us=[], words=[])
    assert not [z for z in report.zones if z.kind in ("blanc", "plan_fige")]
    assert report.score >= 85


def test_laughs_save_a_quiet_moment():
    from cuvio.services import attention_map as am

    signals = _signals(20, silent=[(6.0, 7.2)])
    plain = am.analyze(signals, changes_us=list(range(0, 20_000_000, 3_000_000)))
    assert any(z.kind == "blanc" for z in plain.zones)
    signals.laughs = [(5.5, 7.5)]
    saved = am.analyze(signals, changes_us=list(range(0, 20_000_000, 3_000_000)))
    assert not any(z.kind == "blanc" for z in saved.zones)


def test_slow_start_is_flagged():
    from cuvio.services import attention_map as am

    signals = _signals(20, silent=[(0.0, 1.8)])
    report = am.analyze(signals, changes_us=list(range(0, 20_000_000, 3_000_000)))
    hook = [z for z in report.zones if z.kind == "accroche"]
    assert hook and hook[0].cut_ranges[0][0] == 0
    assert not [z for z in report.zones if z.kind == "blanc" and z.start_us == 0]


def test_fix_order_and_shift():
    from cuvio.services import attention_map as am

    first = am.AttentionZone(1_000_000, 3_000_000, "blanc", 0.8, [], "couper",
                             [(1_200_000, 2_800_000)])
    second = am.AttentionZone(10_000_000, 14_000_000, "plan_fige", 0.6, [], "zoom",
                              splits=[12_000_000])
    ops = am.operations([first, second])
    assert [op[1] for op in ops] == ["zoom", "couper"]
    am.shift_after([second], 1_200_000, 1_600_000)
    assert second.split_us == 10_400_000


# -- carte d'ennui dans Cuvio ----------------------------------------------------------------


def test_attention_map_finds_and_fixes(app, window, media):
    from cuvio.ui import attention_tools

    controller = _load(app, window, media / "face.mp4")
    before = controller.project.timeline.duration_us
    report = attention_tools.attention_job(controller.project, window._ffmpeg_path(),
                                           use_laughs=False)(_worker())
    kinds = {z.kind for z in report.zones}
    assert "blanc" in kinds and "plan_fige" in kinds, report.to_dict()
    attention_tools.show_zones(window, report)
    assert window.timeline_panel.view.attention_zones
    dialog = attention_tools.AttentionDialog(window, report)
    assert dialog.zone_list.count() == len(report.zones)
    dialog._fix(dialog._open())
    timeline = controller.project.timeline
    assert timeline.duration_us < before - 1_500_000
    assert len(timeline.clips) >= 2
    assert any(c.scale_percent > 105 for c in timeline.clips)
    assert all(z.fixed for z in report.zones if z.fix)
    assert controller.history.undo_label == "Carte d'ennui"
    controller.undo()
    assert controller.project.timeline.duration_us == before
    dialog.close()


def test_attention_menu_command_exists(window):
    for command in ("sequence.attention", "sequence.copy_style"):
        assert window.commands.action(command) is not None


# -- style copié -----------------------------------------------------------------------------


def test_reference_analysis(media):
    from cuvio.services import style_copy

    profile = style_copy.analyze_reference(media / "ref.mp4", ffmpeg="ffmpeg")
    kinds = [k for _t, k in profile.boundaries]
    assert kinds.count("coupe") >= 3
    assert "fondu_noir" in kinds and "fondu_enchaine" in kinds
    assert 1.0 <= profile.median_shot <= 2.4
    assert profile.width == 540 and profile.height == 960 and profile.format_key == "9:16"
    assert profile.pause_target is not None and profile.pause_target <= 0.6
    assert profile.look is not None
    if FONT.exists():
        assert profile.captions is not None
        assert 60 <= profile.captions.position_y_percent <= 78
        assert profile.captions.color == "#ffd400"
    text = " ".join(profile.summary())
    assert "fondu au noir" in text and "Plans de" in text
    again = style_copy.StyleProfile.from_dict(profile.to_dict())
    assert again.boundaries == profile.boundaries and again.captions == profile.captions


def test_word_by_word_captions_are_recognised(tmp_path):
    from cuvio.services import style_copy

    if not FONT.exists():
        pytest.skip("pas de police")
    words = "SALUT TOUT LE MONDE ON VA VOIR COMMENT MONTER VITE AVEC CUVIO".split()
    parts = []
    for index, word in enumerate(words):
        a = index * 0.4
        parts.append(f"drawtext=fontfile={FONT}:fontsize=64:fontcolor=white:borderw=5:"
                     f"x=(w-tw)/2:y=h*0.45:text={word}:enable='between(t,{a},{a + 0.38})'")
    path = tmp_path / "mots.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=s=540x960:r=25:d=5", "-vf", ",".join(parts), "-pix_fmt",
                    "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", str(path)], check=True)
    profile = style_copy.analyze_reference(path, ffmpeg="ffmpeg", measure_look=False)
    assert profile.captions is not None and profile.captions.words_per_caption == 1
    assert profile.captions.color == "#ffffff"
    assert 40 <= profile.captions.position_y_percent <= 55


def test_no_captions_on_plain_footage(media):
    from cuvio.services import style_copy

    profile = style_copy.analyze_reference(media / "face.mp4", ffmpeg="ffmpeg",
                                           measure_look=False)
    assert profile.captions is None
    assert profile.boundaries == []


def test_plan_follows_the_reference_rhythm():
    from cuvio.services import style_copy

    profile = style_copy.StyleProfile(
        name="ref", duration_s=20, width=1080, height=1920,
        shots=[1.0, 1.2, 1.0, 2.0, 2.2, 2.0, 2.1, 1.9, 2.0, 2.0],
        boundaries=[(t, "fondu_enchaine" if i % 3 == 0 else "coupe")
                    for i, t in enumerate([1, 2.2, 3.2, 5.2, 7.4, 9.4, 11.5, 13.4, 15.4])],
        pauses=[0.2, 0.3, 0.25, 0.3, 0.2], voice_share=0.8, analysed_s=17.4)
    levels = np.full(300, -20.0, np.float32)
    levels[100:140] = -80.0                     # blanc de 4 s à partir de 10 s
    plan = style_copy.plan_style(profile, total_us=30_000_000,
                                 base_clips=[(0, 15_000_000, "a"), (15_000_000, 30_000_000, "b")],
                                 levels=levels, current_format="16:9")
    assert plan.remove_ranges and 3.0 <= plan.removed_us / 1e6 <= 4.0
    assert len(plan.splits_us) >= 8
    assert plan.format_key == "9:16"
    assert plan.transitions and all(k == "crossfade" for _t, k in plan.transitions)
    # le premier passage de la référence est plus serré : les coupes aussi
    gaps = np.diff([0] + sorted(plan.splits_us))
    assert gaps[0] < np.median(gaps)
    assert style_copy.map_time(12_000_000, plan.remove_ranges) is None
    assert style_copy.map_time(16_000_000, plan.remove_ranges) == 16_000_000 - plan.removed_us


def test_copy_style_makes_a_new_sequence(app, window, media):
    from cuvio.services import style_copy
    from cuvio.ui import attention_tools

    controller = _load(app, window, media / "face.mp4")
    original = controller.project.active_sequence_id
    profile = style_copy.analyze_reference(media / "ref.mp4", ffmpeg="ffmpeg")
    options = {key: True for key, _label in attention_tools.STYLE_OPTIONS}
    plan = attention_tools.style_job(controller.project, window._ffmpeg_path(), profile,
                                     options)(_worker())
    assert plan.splits_us and plan.remove_ranges
    report = controller.make_styled_sequence(plan, "Montage — style ref")
    assert report is not None and report["splits"] >= 3
    project = controller.project
    assert project.active_sequence_id != original
    assert project.settings.height > project.settings.width          # 9:16 comme la référence
    clips = project.timeline.clips
    assert len(clips) >= 4
    assert any(c.scale_percent > clips[0].scale_percent + 1 for c in clips)
    if FONT.exists():
        assert project.subtitle_track.burn_in
        assert abs(project.subtitle_track.position_y_percent
                   - profile.captions.position_y_percent) < 1
    assert controller.history.undo_label == "Style copié"
    controller.undo()
    assert controller.project.active_sequence_id == original
    style_copy.remember(profile)
    assert style_copy.load_library()[0].name == "ref"


def test_style_dialog_disables_what_cannot_be_copied(app, media):
    from cuvio.services import style_copy
    from cuvio.ui.attention_tools import StyleDialog

    profile = style_copy.StyleProfile(name="calme", duration_s=10, width=1920, height=1080,
                                      shots=[10.0], analysed_s=10.0)
    dialog = StyleDialog(profile, "16:9")
    options = dialog.options
    assert not any(options[k] for k in ("tighten", "rhythm", "transitions", "captions",
                                         "format", "colors"))


# -- Claude / ChatGPT ------------------------------------------------------------------------


def test_claude_attention_map_and_copy_style(app, window, media):
    from cuvio.claude_connector import mcp_server

    names = {tool["name"] for tool in mcp_server.TOOLS}
    assert {"attention_map", "copy_style"} <= names
    controller = _load(app, window, media / "face.mp4")
    before = controller.project.timeline.duration_us

    def call(method, params, timeout=180):
        answers = []
        window.claude_link.tools(method, params, answers.append)
        assert _wait(app, lambda: answers, timeout), method
        return answers[0]

    def finish(answer):
        assert answer["ok"], answer
        data = answer["data"]
        end = time.time() + 180
        while data.get("etat") == "en_cours" and time.time() < end:
            data = call("get_job", {"job_id": data["job_id"], "wait": 5})["data"]
        assert data["etat"] == "fini", data
        return data["resultat"]

    result = finish(call("attention_map", {"laughs": False}))
    assert result["attention_sur_100"] < 90 and result["zones"]
    assert controller.project.timeline.duration_us == before
    result = finish(call("attention_map", {"fix": "tout", "laughs": False}))
    assert result["corrections"]["coupes"] >= 1
    assert controller.project.timeline.duration_us < before
    assert window.timeline_panel.view.attention_zones == [] or all(
        level in ("orange", "rouge") for _a, _b, level in window.timeline_panel.view.attention_zones)
    controller.undo()
    assert call("copy_style", {"path": str(media / "nope.mp4")})["ok"] is False
    result = finish(call("copy_style", {"path": str(media / "ref.mp4")}))
    assert result["coupes_ajoutees"] >= 3 and "— style ref" in result["sequence_active"]
    listed = call("copy_style", {"list": True})["data"]["styles"]
    assert listed and listed[0]["nom"] == "ref"


def test_version():
    import cuvio
    from cuvio.claude_connector import mcp_server

    assert cuvio.__version__.startswith(("1.12", "1.13"))
    assert mcp_server.SERVER_VERSION == cuvio.__version__
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert f'version = "{cuvio.__version__}"' in text and "faster-whisper==1.2.1" in text
