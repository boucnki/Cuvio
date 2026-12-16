"""V0.16.0 : sourires, parties de la musique, ralentis, titres, marqueurs."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from cuvio.services import music_edit as me
from test_temps_visibles_v0152 import _music_controller


def test_smile_amount():
    assert me.smile_amount(10.0, 8.0) == 0.0
    assert me.smile_amount(10.0, 12.0) == 1.0
    assert 0.3 < me.smile_amount(10.0, 10.0) < 0.7
    assert me.smile_amount(0.0, 5.0) == 0.0


def _music(levels):
    beats = [i * 0.5 for i in range(len(levels) * 4)]
    energy = [v for v in levels for _ in range(4)]
    return me.MusicAnalysis(len(beats) * 0.5, beats, 120.0, 0, energy)


def test_music_sections_follow_the_energy():
    music = _music([0.1] * 8 + [0.5] * 8 + [0.9] * 8 + [0.1] * 8)
    sections = me.music_sections(music)
    names = [n for _, n in sections]
    assert names[0] == "Calme" and "Fort" in names and names[-1] == "Calme"
    assert sections[0][0] == 0.0
    assert all(b > a for (a, _), (b, _) in zip(sections, sections[1:]))
    assert me.music_sections(_music([0.5] * 32)) == []       # musique égale : rien


def test_slow_motion_titles_and_markers(tmp_path):
    controller = _music_controller(tmp_path)
    project = controller.project
    project.media["v"].fps_numerator = 60
    shots = [me.PlannedShot(i * 2.0, (i + 1) * 2.0, 0.2 if i % 2 == 0 else 0.9, "v", 5.0 + i * 10)
             for i in range(6)]
    plan = me.MusicEditPlan(0.0, 12.0, shots, "auto", 60.0, 4.0, 9.0, False,
                            beats=[i * 0.5 for i in range(24)],
                            strong_beats=[i * 2.0 for i in range(6)],
                            sections=[(0.0, "Calme"), (6.0, "Fort")])
    controller.create_music_edit("m", plan, slow_motion=True, section_markers=True,
                                 opening_title="Mon vlog", closing_title="À bientôt")
    timeline = controller.project.timeline
    clips = sorted((c for c in timeline.clips if c.track == 0), key=lambda c: c.timeline_start_us)
    slow = [c for c in clips if c.speed_percent == 50.0]
    assert len(slow) == 3
    for a, b in zip(clips, clips[1:]):                       # toujours bout à bout
        assert abs(a.timeline_end_us - b.timeline_start_us) <= 1
    assert slow[0].source_duration_us == slow[0].duration_us // 2
    assert [t.text for t in sorted(timeline.title_clips, key=lambda t: t.timeline_start_us)] == [
        "Mon vlog", "À bientôt"]
    assert timeline.title_clips[0].property_keyframes["opacity_percent"][0].value == 0.0
    assert [m.name for m in controller.project.markers] == ["Calme", "Fort"]
    # 30 i/s : pas de ralenti (il saccaderait).
    project = controller.project
    project.media["v"].fps_numerator = 30
    controller.create_music_edit("m", plan, slow_motion=True)
    assert not [c for c in controller.project.timeline.clips if c.speed_percent != 100.0]


def test_color_solver_closes_the_gap():
    from cuvio.services import color_match as cm

    reference = cm.ColorStats(120.0, 40.0, 6.0)
    current = cm.ColorStats(90.0, 25.0, -4.0)

    def apply(values):                       # modèle volontairement différent des formules
        return cm.ColorStats(current.luma + values.exposure_ev * 24.0,
                             current.saturation * values.saturation_percent / 100.0 * 0.9,
                             current.warmth + values.temperature_percent * 0.3)

    match = cm.solve(reference, current, apply)
    got = apply(match)
    assert reference.distance(got) < 0.35 * reference.distance(current)
    assert cm.solve(reference, reference, apply).is_neutral
    worse = cm.solve(reference, current, lambda values: cm.ColorStats(0.0, 0.0, 99.0))
    assert worse.is_neutral                   # jamais pire que de ne rien faire
    text = ("lavfi.signalstats.YAVG=100\nlavfi.signalstats.UAVG=120\n"
            "lavfi.signalstats.VAVG=130\nlavfi.signalstats.SATAVG=20\n")
    stats = cm.parse_stats(text)
    assert stats.luma == 100.0 and stats.warmth == 10.0 and cm.parse_stats("") is None


def _subtitled_controller(tmp_path):
    from cuvio.core.models import TimelineClip
    from cuvio.core.models.subtitle import SubtitleCue

    controller = _music_controller(tmp_path)
    project = controller.project
    project.timeline.clips.append(TimelineClip(
        id="c", media_id="v", timeline_start_us=0, source_in_us=0, source_out_us=30_000_000,
        track=0))
    controller.timeline_engine.set_timeline(project.timeline)
    project.subtitles = [
        SubtitleCue(1_000_000, 2_000_000, "Bonjour à tous"),
        SubtitleCue(5_040_000, 6_000_000, "On parle de Star Wars"),
        SubtitleCue(10_000_000, 11_000_000, "Rien à voir"),
        SubtitleCue(20_000_000, 21_000_000, "Encore Star Wars ici"),
    ]
    return controller


def test_best_moments_from_speech(tmp_path):
    controller = _subtitled_controller(tmp_path)
    assert controller.create_sequence_from_text("zzz") is None
    count = len(controller.project.sequences)
    assert controller.create_sequence_from_text("star wars, bonjour")
    project = controller.project
    assert len(project.sequences) == count + 1
    clips = sorted(project.timeline.clips, key=lambda c: c.timeline_start_us)
    assert len(clips) == 3 and clips[0].timeline_start_us == 0
    for a, b in zip(clips, clips[1:]):
        assert a.timeline_end_us == b.timeline_start_us
    assert [c.text for c in project.subtitles] == [
        "Bonjour à tous", "On parle de Star Wars", "Encore Star Wars ici"]
    assert clips[1].source_in_us == 5_040_000 - 250_000 or abs(
        clips[1].source_in_us - 4_790_000) < 40_000
    assert project.subtitles[1].start_us >= clips[1].timeline_start_us


def test_subtitles_snap_to_beats(tmp_path):
    controller = _subtitled_controller(tmp_path)
    assert controller.snap_subtitles_to_beats() == 0          # pas de temps : rien
    controller.project.timeline.beat_grid_us = [i * 500_000 for i in range(60)]
    assert controller.snap_subtitles_to_beats() == 1
    starts = sorted(c.start_us for c in controller.project.subtitles)
    assert starts == [1_000_000, 5_000_000, 10_000_000, 20_000_000]
