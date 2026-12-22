"""V1.11.0 : sous-titres sans ponctuation du tout, plusieurs personnes qui parlent."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402

from cuvio.core.models import Project, SubtitleCue, SubtitleWord  # noqa: E402
from cuvio.core.models.subtitle import SubtitleTrackSettings  # noqa: E402

S = 1_000_000


def test_version():
    import cuvio
    assert cuvio.__version__.startswith(("1.11", "1.12", "1.13"))


# ------------------------------------------------------------------ ponctuation
def test_strong_option_removes_question_and_exclamation_marks():
    from cuvio.core.subtitle_lines import strip_punctuation

    text = "Tu viens ? Oui, j'arrive !\n« Vraiment ?! » Bon..."
    assert strip_punctuation(text) == "Tu viens ? Oui j'arrive !\n« Vraiment ?! » Bon"
    assert strip_punctuation(text, True) == "Tu viens Oui j'arrive\n« Vraiment » Bon"
    assert strip_punctuation("? !", True) == "? !"          # jamais de mot vide


def test_track_setting_round_trip_and_old_projects_unchanged():
    old = SubtitleTrackSettings().to_dict()
    assert "hide_all_punctuation" not in old and "dialogue_dashes" not in old
    track = SubtitleTrackSettings(hide_all_punctuation=True, dialogue_dashes=False)
    assert track.hide_punctuation                        # « aucune » inclut virgules et points
    again = SubtitleTrackSettings.from_dict(track.to_dict())
    assert again.hide_all_punctuation and not again.dialogue_dashes
    assert SubtitleTrackSettings.from_dict({}).dialogue_dashes


def test_render_view_hides_every_mark():
    from cuvio.engines.subtitle_render import _punctuation_view

    project = Project()
    project.subtitle_track.hide_punctuation = True
    project.subtitle_track.hide_all_punctuation = True
    cue = SubtitleCue(start_us=0, end_us=S, text="Quoi ? Non !",
                      words=[SubtitleWord("Quoi", 0, 300_000), SubtitleWord("?", 300_000, 310_000),
                             SubtitleWord("Non", 400_000, 700_000), SubtitleWord("!", 700_000, 710_000)])
    view = _punctuation_view(project, cue)
    assert "?" not in view.text.replace("? ", "") or view.text.split() == ["Quoi", "?", "Non", "!"]
    worded = SubtitleCue(start_us=0, end_us=S, text="Quoi? Non!",
                         words=[SubtitleWord("Quoi?", 0, 300_000), SubtitleWord("Non!", 400_000, 700_000)])
    view = _punctuation_view(project, worded)
    assert view.text == "Quoi Non" and [w.text for w in view.words] == ["Quoi", "Non"]


def test_window_checkboxes_send_both_settings():
    from PySide6.QtWidgets import QApplication

    from cuvio.ui.subtitle_window import SubtitleWindow

    QApplication.instance() or QApplication([])
    window = SubtitleWindow()
    window.set_project(Project())
    sent = []
    window.trackSettingsChanged.connect(sent.append)
    assert not window.strong_punctuation_checkbox.isEnabled()
    window.punctuation_checkbox.setChecked(True)
    assert window.strong_punctuation_checkbox.isEnabled()
    window.strong_punctuation_checkbox.setChecked(True)
    assert sent[-1] == {"hide_all_punctuation": True, "hide_punctuation": True}
    window.punctuation_checkbox.setChecked(False)
    assert sent[-1] == {"hide_punctuation": False, "hide_all_punctuation": False}
    assert window.dialogue_checkbox.isChecked()
    window.dialogue_checkbox.setChecked(False)
    assert sent[-1] == {"dialogue_dashes": False}


# ---------------------------------------------------------------- personnes
def _cue(text, start, end, speaker):
    words, t = [], start
    step = (end - start) // max(1, len(text.split()))
    for word in text.split():
        words.append(SubtitleWord(word, t, t + step - 1_000))
        t += step
    return SubtitleCue(start_us=start, end_us=end, text=text, words=words, speaker=speaker)


def test_quick_replies_share_one_dialogue_caption():
    from cuvio.services.speaker_assign import dialogue_cues, is_dialogue

    cues = [_cue("Tu viens ce soir ?", 0, 1_500_000, "p1"),
            _cue("Oui, j'arrive.", 1_700_000, 2_600_000, "p2"),
            _cue("Alors je t'explique tout le programme de la soirée en détail.",
                 4_000_000, 8_000_000, "p1")]
    out = dialogue_cues(cues)
    assert len(out) == 2 and is_dialogue(out[0])
    assert out[0].text == "– Tu viens ce soir ?\n– Oui, j'arrive."
    assert out[0].start_us == 0 and out[0].end_us == 2_600_000 and out[0].speaker == ""
    assert out[0].words_match_text()                    # le mot à mot reste possible
    assert out[1].text.startswith("Alors")


def test_long_or_distant_replies_stay_apart():
    from cuvio.services.speaker_assign import dialogue_cues

    far = [_cue("Bonjour.", 0, 800_000, "p1"), _cue("Salut.", 2_500_000, 3_000_000, "p2")]
    assert len(dialogue_cues(far)) == 2
    same = [_cue("Bonjour.", 0, 800_000, "p1"), _cue("Ça va ?", 900_000, 1_500_000, "p1")]
    assert len(dialogue_cues(same)) == 2
    unknown = [_cue("Bonjour.", 0, 800_000, ""), _cue("Salut.", 900_000, 1_500_000, "p2")]
    assert len(dialogue_cues(unknown)) == 2


class _Embedder:
    """Voix « A » = son positif, « B » = son négatif (empreinte selon le signe moyen)."""

    def embed(self, chunk):
        share = float((chunk > 0).mean())
        vector = np.array([share, 1.0 - share])
        return vector / np.linalg.norm(vector)


def test_an_interjection_inside_a_piece_gets_its_own_speaker():
    from cuvio.services.speaker_service import refine_units

    rate = 16_000
    samples = np.full(rate * 6, 0.5, np.float32)
    samples[int(2.5 * rate):int(3.5 * rate)] = -0.5           # « Oui ! » de B au milieu de A
    units = [(int(t * S), int((t + 0.5) * S)) for t in np.arange(0, 6, 0.5)]
    labels = [0] * len(units)                                 # le morceau entier donné à A
    centres = np.array([[1.0, 0.0], [0.0, 1.0]])
    refined, _overlap, changed = refine_units(samples, units, labels, centres, _Embedder())
    assert refined[5] == 1 and refined[6] == 1 and changed >= 2
    assert refined[0] == 0 and refined[-1] == 0


def test_one_voice_is_never_refined():
    from cuvio.services.speaker_service import refine_units

    labels = [0, 0, 0]
    out, _overlap, changed = refine_units(np.zeros(16_000 * 3, np.float32),
                                          [(0, S), (S, 2 * S), (2 * S, 3 * S)], labels,
                                          np.array([[1.0, 0.0]]), _Embedder())
    assert out == labels and changed == 0


def test_dialogue_caption_renders_on_two_lines():
    from cuvio.engines.subtitle_render import subtitle_cue_layers
    from cuvio.services.speaker_assign import dialogue_cues

    project = Project()
    project.subtitles = dialogue_cues([_cue("Tu viens ?", 0, S, "p1"),
                                       _cue("J'arrive.", 1_100_000, 2 * S, "p2")])
    layers = subtitle_cue_layers(project, project.subtitles[0])
    assert layers and "\n" in layers[0].text and layers[0].text.count("–") == 2


def test_detection_builds_dialogues_by_default():
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_qui_parle_v0133 import ControllerTests

    case = ControllerTests()
    controller = case._controller()  # noqa: SLF001
    assert controller.project.subtitle_track.dialogue_dashes
    assert controller.apply_speaker_detection(case._result(controller, [0, 0, 1, 0]))  # noqa: SLF001
    texts = [cue.text for cue in controller.project.subtitles]
    assert any(text.count("–") == 2 for text in texts), texts
    controller.undo()
    assert len(controller.project.subtitles) == 2
