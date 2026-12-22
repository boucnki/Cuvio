"""V1.10.0 : mesuré sur le PC de Clément (lecture 1080p, ponctuation des sous-titres)."""
from __future__ import annotations

from types import SimpleNamespace

ROOT = __import__("pathlib").Path(__file__).resolve().parents[2]


def test_version():
    import cuvio
    assert cuvio.__version__.startswith(("1.10", "1.11", "1.12", "1.13"))


def test_soft_hint_drops_the_copyable_last_sentence():
    from cuvio.services.transcription_service import soft_punctuation_hint

    assert soft_punctuation_hint("fr") == "Bonjour à tous ! Aujourd'hui, je vous explique tout, d'accord ?"
    assert "parti" not in soft_punctuation_hint("fr").lower()
    assert "Let's go" not in soft_punctuation_hint("en")
    assert soft_punctuation_hint("xx") == ""


def test_a_hint_sentence_copied_alone_is_dropped():
    from cuvio.services.transcription_service import copies_hint, soft_punctuation_hint

    hint = soft_punctuation_hint("fr")
    assert copies_hint(SimpleNamespace(text=" Bonjour à tous !"), hint)
    assert copies_hint(SimpleNamespace(text="Aujourd’hui, je vous explique tout, d'accord ?"), hint)
    assert not copies_hint(SimpleNamespace(text="Bonjour à tous, moi c'est Romane."), hint)
    assert not copies_hint(SimpleNamespace(text="Bonjour à tous !"), "")


def test_subtitle_credits_without_a_name_are_invented():
    from cuvio.services.transcription_service import is_hallucination

    for text in ("Sous-titrage FR ?", "Sous-titrage FR?", "Sous-titrage"):
        assert is_hallucination(SimpleNamespace(text=text))
    assert not is_hallucination(SimpleNamespace(text="Le sous-titrage est long."))


def _regions():
    import numpy as np

    from cuvio.services import audio_kind as ak
    return [(1.0, 50.0)], ak.SpeechMap(np.ones(200, np.float32), np.zeros(200, np.float32),
                                        np.ones(200, bool))


class _Model:
    def __init__(self):
        self.calls = []

    def transcribe(self, audio, **options):
        self.calls.append(options)
        return iter([]), SimpleNamespace(language="fr", language_probability=1.0)


def test_sequential_pieces_are_read_one_by_one_with_the_hint():
    import numpy as np

    from cuvio.services.transcription_service import TranscriptionService

    regions, smap = _regions()

    class Model(_Model):
        def transcribe(self, audio, **options):
            self.calls.append(dict(options, samples=len(audio)))
            word = SimpleNamespace(start=0.5, end=1.0, word=" Salut")
            return iter([SimpleNamespace(start=0.5, end=1.0, text=" Salut.", words=[word])]), None

    model = Model()
    segments, _info = TranscriptionService()._decode(
        model, np.zeros(16000 * 60, np.float32),
        {"_regions": regions, "_speech_map": smap, "_punctuation": "Salut !"}, False, "cpu")
    segments = list(segments)
    assert len(model.calls) >= 3                       # 49 s -> passages de 20 s au plus
    assert all(call["initial_prompt"] == "Salut !" for call in model.calls)
    assert all("clip_timestamps" not in call and "hotwords" not in call for call in model.calls)
    assert all(call["samples"] <= 20 * 16000 + 1 for call in model.calls)
    assert segments[0].start == 1.5 and segments[0].words[0].start == 1.5   # décalés
    assert segments[1].start > 10.0 and segments[-1].start > 35.0


def test_batches_get_no_hint_but_a_token_cap():
    from unittest import mock

    import faster_whisper
    import numpy as np

    from cuvio.services.transcription_service import TranscriptionService

    regions, smap = _regions()
    seen = []

    class Pipeline:
        def __init__(self, model):
            pass

        def transcribe(self, audio, **options):
            seen.append(options)
            return iter([]), None

    with mock.patch.object(faster_whisper, "BatchedInferencePipeline", Pipeline):
        TranscriptionService()._decode(_Model(), np.zeros(16000 * 60, np.float32),
                                       {"_regions": regions, "_speech_map": smap, "_punctuation": "Salut !"},
                                       True, "cuda")
    assert "initial_prompt" not in seen[0] and "hotwords" not in seen[0]
    assert seen[0]["max_new_tokens"] == 224


def test_1080p_is_read_by_the_processor_and_4k_by_the_card():
    from cuvio.services.live_preview_service import GPU_SCALE_MIN_PIXELS

    assert 1080 * 1920 <= GPU_SCALE_MIN_PIXELS < 2160 * 3840
    source = (ROOT / "src" / "cuvio" / "services" / "live_preview_service.py").read_text(encoding="utf-8")
    assert "and media.width * media.height > GPU_SCALE_MIN_PIXELS" in source


def test_cuts_fall_in_the_quietest_moment():
    import numpy as np

    from cuvio.services.audio_kind import quietest_point, split_for_batches

    rng = np.random.default_rng(0)
    audio = rng.standard_normal(16000 * 30).astype(np.float32)
    audio[int(16000 * 15.2):int(16000 * 15.3)] = 0.0          # pause entre deux mots
    assert 15.19 <= quietest_point(audio, 12.0, 20.0) <= 15.31
    pieces = split_for_batches([(0.0, 30.0)], None, 20.0, audio=audio)
    assert 15.19 <= pieces[0][1] <= 15.31 and pieces[-1][1] == 30.0
    assert split_for_batches([(0.0, 30.0)], None, 20.0) == [(0.0, 20.0), (20.0, 30.0)]


def test_loops_and_wordless_seconds_are_invented():
    from cuvio.services.transcription_service import is_hallucination

    assert is_hallucination(SimpleNamespace(text="..............."))
    assert is_hallucination(SimpleNamespace(text=" ... ... ... ... ..."))
    assert is_hallucination(SimpleNamespace(text=" ...", start=24.4, end=37.2))
    assert is_hallucination(SimpleNamespace(text="non non non non non non"))
    assert not is_hallucination(SimpleNamespace(text="Attends... quoi ? Bon..."))
    assert not is_hallucination(SimpleNamespace(text="Bon. Non, non, non."))
