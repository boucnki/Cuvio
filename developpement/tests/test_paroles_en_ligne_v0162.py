"""V0.16.2 : paroles cherchées en ligne (fiches inventées pour les tests)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from cuvio.core.models import SubtitleCue
from cuvio.core.models.subtitle import SubtitleWord
from cuvio.services import lyrics_online as lo

_KEEP: list = []
LRC = """[ar:Groupe Test]
[00:10.00] le soleil se lève sur la ville
[00:14.50] on marche sans savoir où aller
[00:19.00]
[00:30.25] la nuit revient et tout recommence
[00:34.00] demain sera un autre jour
"""


def test_guess_song_from_file_names():
    assert lo.guess_song("Adèle Castillon - Été avec toi (Clip Officiel) [IF04M75KBC0].wav") == (
        "Adèle Castillon", "Été avec toi")
    assert lo.guess_song("Cantina Band [Y7vJVKsDfn4].mp3") == ("", "Cantina Band")
    assert lo.guess_song("03 - Ma chanson (Live).mp3")[1].startswith("Ma chanson")
    assert lo.guess_song("Artiste_-_Titre_Official_Video.mp4") == ("Artiste", "Titre")


def test_parse_lrc_and_cues():
    lines = lo.parse_lrc(LRC)
    assert [start for start, _ in lines] == [10_000_000, 14_500_000, 19_000_000, 30_250_000,
                                             34_000_000]
    assert lines[2][1] == ""                                   # fin d'un passage chanté
    cues = lo.cues_from_lines(lines, to_timeline=lambda v: v - 5_000_000 if v >= 5_000_000 else None,
                              end_us=60_000_000)
    assert [c.start_us for c in cues] == [5_000_000, 9_500_000, 25_250_000, 29_000_000]
    assert cues[1].end_us == 14_000_000                        # jusqu'à la ligne vide
    assert cues[0].words[0].start_us == cues[0].start_us and len(cues[0].words) == 7
    assert all(a.end_us <= b.start_us for a, b in zip(cues, cues[1:]))


def test_find_lyrics_prefers_synced_and_close_duration():
    calls = []

    def fetch(url, _timeout):
        calls.append(url)
        if "/get?" in url:
            return None
        return [
            {"trackName": "Été avec toi", "artistName": "Adèle Castillon", "duration": 190,
             "plainLyrics": "a\nb", "syncedLyrics": None},
            {"trackName": "Été avec toi", "artistName": "Adèle Castillon", "duration": 196,
             "plainLyrics": "a\nb", "syncedLyrics": LRC},
            {"trackName": "Autre chose", "artistName": "X", "duration": 196, "syncedLyrics": LRC},
        ]

    record = lo.find_lyrics("Adèle Castillon", "Été avec toi", 196.0, fetch=fetch)
    assert record is not None and record.has_synced and record.duration_s == 196
    assert "artist_name=" in calls[0] and "duration=196" in calls[0]
    assert lo.find_lyrics("A", "B", 100.0, fetch=lambda u, t: [] if "search" in u else None) is None
    assert lo.find_lyrics("", "", 100.0, fetch=fetch) is None


def _heard(lines, shift):
    cues = []
    for start, text in lines:
        if not text:
            continue
        tokens = text.split()
        words = [SubtitleWord(t, start + shift + i * 400_000, start + shift + i * 400_000 + 300_000)
                 for i, t in enumerate(tokens)]
        cues.append(SubtitleCue(start + shift, start + shift + len(tokens) * 400_000, text,
                                words=words))
    return cues


def test_offset_from_what_was_heard():
    lines = lo.parse_lrc(LRC)
    heard = _heard(lines, 7_300_000)                          # le clip a 7,3 s d'introduction
    heard[1].text = "on marche sans savoir ou aler"           # Whisper se trompe un peu
    assert abs(lo.offset_from_heard(lines, heard) - 7_300_000) < 50_000
    assert lo.offset_from_heard(lines, []) is None


def test_plain_lyrics_follow_the_heard_words():
    lines = lo.parse_lrc(LRC)
    plain = "\n".join(text for _s, text in lines if text)
    heard = _heard([lines[0], lines[3]], 0)                   # Whisper n'entend que 2 lignes
    cues = lo.align_plain(plain, heard, end_us=60_000_000)
    assert [c.text for c in cues] == [text for _s, text in lines if text]
    assert cues[0].start_us == 10_000_000 and cues[2].start_us == 30_250_000
    assert cues[0].start_us < cues[1].start_us < cues[2].start_us < cues[3].start_us
    assert lo.align_plain(plain, [], end_us=60_000_000) == []


def _run_lyrics(monkeypatch, service, record):
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication

    import test_paroles_v0161 as base
    from cuvio.controllers.transcription_controller import TranscriptionController

    QApplication.instance() or QApplication([])
    monkeypatch.setattr(lo, "find_lyrics", lambda artist, title, duration, **_k: record)
    controller = TranscriptionController()
    controller._service = service
    project = base._project_with_music()
    music = next(c for c in project.timeline.clips if c.id == "mus")
    music.source_in_us, music.source_out_us = 5_000_000, 45_000_000   # la musique commence à 5 s
    project.timeline.beat_grid_us = [i * 500_000 for i in range(120)]
    got, failed = [], []
    loop = QEventLoop()
    controller.completed.connect(lambda cues: (got.extend(cues), loop.quit()))
    controller.failed.connect(lambda message: (failed.append(message), loop.quit()))
    guard = QTimer()
    guard.setSingleShot(True)
    guard.timeout.connect(loop.quit)
    guard.start(20_000)
    controller.start(project, language=None, lyrics=True, song=("Groupe Test", "Chanson"))
    loop.exec()
    guard.stop()
    controller.shutdown()
    QApplication.processEvents()
    _KEEP.append(controller)
    return controller, got, failed


class _Service:
    lyrics_mode = False
    last_language = ""
    model_size = "test"
    keep_fillers = False
    vocabulary = ""

    def __init__(self, heard=None, error=None):
        self.heard, self.error, self.calls = heard or [], error, 0

    def set_profile(self, _p):
        pass

    def cancel(self):
        pass

    def transcribe_project(self, *a, **k):
        self.calls += 1
        if self.error:
            from cuvio.services.transcription_service import TranscriptionError
            raise TranscriptionError(self.error)
        return list(self.heard)


def test_online_lyrics_are_placed_where_they_are_sung(monkeypatch):
    # Dans cette version, chaque ligne est chantée 1,2 s plus tard que la fiche
    # (fichier 10 s → montage 5 s ; chanté à 6,2 s).
    lines = [(start - 5_000_000, text) for start, text in lo.parse_lrc(LRC)]
    heard = _heard(lines, 1_200_000)
    service = _Service(heard=heard)
    controller, got, failed = _run_lyrics(monkeypatch, service,
                                          lo.LyricsRecord("Groupe Test", "Chanson", 60.0, synced=LRC))
    assert not failed, failed
    assert service.calls == 1                                    # l'écoute a bien eu lieu
    assert [c.text for c in got] == [t for _s, t in lines if t]
    for cue, (start, _text) in zip(got, [(s, t) for s, t in lines if t]):
        assert abs(cue.start_us - (start + 1_200_000)) <= 100_000, (cue.start_us, start)
    assert "écoute" in controller.lyrics_source


def test_if_listening_fails_the_record_times_are_used(monkeypatch):
    service = _Service(error="Modèle introuvable")
    controller, got, failed = _run_lyrics(monkeypatch, service,
                                          lo.LyricsRecord("Groupe Test", "Chanson", 60.0, synced=LRC))
    assert not failed, failed
    assert len(got) == 4 and 0 <= 5_000_000 - got[0].start_us < 40_000
    assert "sans écoute" in controller.lyrics_source


def test_align_synced_follows_drift_and_ignores_a_wrong_chorus():
    base = [(i * 4_000_000, f"ligne numero {i} avec des mots uniques {i}") for i in range(12)]
    # La version entendue dérive : +0,5 s au début, +2,5 s à la fin.
    heard_lines = [(start + 500_000 + i * 180_000, text) for i, (start, text) in enumerate(base)]
    heard = _heard(heard_lines, 0)
    del heard[5]                                                  # une ligne pas entendue
    cues, summary = lo.align_synced(base, heard, end_us=80_000_000)
    assert len(cues) == 12 and summary["heard_lines"] == 11
    for cue, (expected, _text) in zip(cues, heard_lines):
        assert abs(cue.start_us - expected) <= 150_000, (cue.start_us, expected)
    # Mots entendus : leur vrai moment.
    first = cues[0]
    assert first.words[1].start_us == heard[0].words[1].start_us
    assert all(a.end_us <= b.start_us for a, b in zip(cues, cues[1:]))
    # Rien d'entendu : la fiche telle quelle.
    plain, summary = lo.align_synced(base, [], end_us=80_000_000)
    assert plain[0].start_us == 0 and summary["heard_lines"] == 0


def test_a_line_already_started_shows_from_the_beginning():
    lines = lo.parse_lrc(LRC)
    start = 12_000_000                                  # la musique du montage commence à 0:12

    def inside(value):
        return None if value >= 40_000_000 else max(value, start)

    cues = lo.cues_from_lines(lines, to_timeline=inside, end_us=40_000_000)
    assert cues[0].start_us == start and cues[0].text.startswith("le soleil")
    assert cues[0].end_us == 14_500_000
    assert all(c.end_us - c.start_us >= lo.MIN_LINE_US for c in cues)


def test_a_repeated_chorus_stays_in_place():
    # V0.16.3 : refrain chanté 4 fois ; Whisper n'entend que certaines fois.
    chorus = "on danse encore sous la pluie ce soir"
    verse = ["premier couplet qui commence doucement", "deuxieme ligne du premier couplet",
             "troisieme ligne avant le refrain"]
    lines, t = [], 10_000_000
    for repeat in range(4):
        for text in verse:
            lines.append((t, f"{text} {repeat}"))
            t += 3_000_000
        for _ in range(2):
            lines.append((t, chorus))
            t += 3_000_000
    truth = [(start + 2_000_000, text) for start, text in lines]       # +2 s dans cette version
    heard_lines = [line for k, line in enumerate(truth)
                   if not (line[1] == chorus and k % 3 == 0)]          # refrains manqués
    heard = _heard(heard_lines, 0)
    cues, summary = lo.align_synced(lines, heard, end_us=200_000_000)
    assert abs(summary["global_offset_ms"] - 2000) <= 500           # approché, affiné ligne par ligne
    assert len(cues) == len(lines)
    for cue, (expected, _text) in zip(cues, truth):
        assert abs(cue.start_us - expected) <= 150_000, (cue.text, cue.start_us, expected)


def test_lyrics_language():
    french = " ".join(["je ne sais pas si tu es là mais on danse et la nuit est à nous"] * 3)
    english = " ".join(["i know that you love me and all the night is ours with you"] * 3)
    assert lo.lyrics_language(french) == "fr"
    assert lo.lyrics_language(english) == "en"
    assert lo.lyrics_language("la la la") is None
