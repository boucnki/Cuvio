"""V0.16.2 : rythme (1er temps, tempo exact), export en morceaux, lecture 4K."""
import sys
from pathlib import Path

import numpy as np

from cuvio.services import music_edit as me

sys.path.insert(0, str(Path(__file__).parent))

SR = me.SAMPLE_RATE


def _drums(seconds=40.0, period=0.5, start=0.23, kick_on=(0, 2), jitter=0.0, seed=1):
    """Grosse caisse (grave) sur les temps 1 et 3, caisse claire (aiguë, plus
    forte) sur 2 et 4 : le piège qui trompait l'ancienne détection."""

    rng = np.random.default_rng(seed)
    x = np.zeros(int(seconds * SR), np.float32)
    t = np.arange(int(0.12 * SR)) / SR
    kick = (0.9 * np.sin(2 * np.pi * 55 * t) * np.exp(-30 * t)).astype(np.float32)
    snare = (1.4 * rng.standard_normal(t.size) * np.exp(-40 * t)).astype(np.float32)
    k = 0
    beat = start
    while beat < seconds - 0.2:
        at = int((beat + rng.uniform(-jitter, jitter)) * SR)
        sound = kick if (k % 4) in kick_on else snare
        x[at:at + sound.size] += sound[: max(0, x.size - at)]
        k += 1
        beat = start + k * period
    return x


def test_downbeat_is_the_kick_not_the_snare():
    music = me.music_from_samples(_drums(), 40.0)
    assert abs(music.bpm - 120.0) < 0.3
    first = [b for i, b in enumerate(music.beats) if music.is_downbeat(i)]
    # Les 1ers temps tombent sur une grosse caisse (k = 0 mod 4 ou 2 mod 4).
    positions = {int(round((b - 0.23) / 0.5)) % 4 for b in first}
    assert positions <= {0, 2}, positions


def test_regular_grid_is_exact_and_falls_back_when_irregular():
    samples = _drums(jitter=0.004)
    music = me.music_from_samples(samples, 40.0)
    steps = np.diff(music.beats)
    assert steps.max() - steps.min() < 0.002                   # tempo constant
    offset = (((np.asarray(music.beats) - 0.23) / 0.5 + 0.5) % 1 - 0.5) * 500
    assert np.abs(offset).max() < 15                           # à moins de 15 ms des coups
    # Musique jouée sans métronome (tempo qui accélère) : pas de grille forcée.
    x = np.zeros(int(40 * SR), np.float32)
    t = np.arange(int(0.1 * SR)) / SR
    hit = (np.sin(2 * np.pi * 60 * t) * np.exp(-30 * t)).astype(np.float32)
    beat, period = 0.2, 0.6
    while beat < 39.5:
        x[int(beat * SR):int(beat * SR) + hit.size] += hit
        beat += period
        period *= 0.985
    tracked = [b for b in me.track_beats(x) if b < 39.9]
    assert me.regular_beat_grid(x, tracked, 40.0) is None


def test_two_beat_shots_start_on_beat_one_or_three():
    music = me.music_from_samples(_drums(seconds=60.0), 60.0)
    shots = me.shot_lengths(music, 0.0, 60.0, "energique")
    index = {round(b, 4): i for i, b in enumerate(music.beats)}
    for start, end in shots[1:]:
        i = index.get(round(start, 4))
        if i is None:
            continue
        length = round((end - start) / music.beat_period)
        position = (i - music.downbeat_phase) % 4
        if length >= 4:
            assert position == 0
        elif length == 2:
            assert position in (0, 2)


def test_heavy_4k_clips_make_smaller_playback_windows():
    from cuvio.core.models import Project, TimelineClip
    from cuvio.core.models.media import MediaAsset
    from cuvio.services.playback_windows import playback_windows

    def project(width, height):
        p = Project()
        for i in range(3):
            p.media[f"m{i}"] = MediaAsset.from_dict({
                "id": f"m{i}", "source_path": __file__, "filename": "x.mp4",
                "duration_us": 60_000_000, "width": width, "height": height,
                "fps_numerator": 30, "fps_denominator": 1, "has_video": True})
        for k in range(40):
            p.timeline.clips.append(TimelineClip(
                id=f"c{k}", media_id=f"m{k % 3}", timeline_start_us=k * 1_000_000,
                source_in_us=k * 1_000_000, source_out_us=(k + 1) * 1_000_000))
        return p

    light = playback_windows(project(1920, 1080), 0)
    heavy = playback_windows(project(2160, 3840), 0)
    assert len(heavy) > len(light)
    four_k = project(2160, 3840)
    for start, end in heavy:
        count = sum(1 for c in four_k.timeline.clips
                    if c.timeline_end_us > start and c.timeline_start_us < end)
        assert count <= 8


def test_failed_card_segment_is_redone_on_the_processor(tmp_path):
    from cuvio.engines.export_engine import ExportEngine, _Job, _JobFeed

    def writer(path):
        return [sys.executable, "-c", f"open({str(path)!r}, 'wb').write(b'x'); print('out_time_us=1000')"]

    fail = [sys.executable, "-c", "import sys; print('Cannot allocate memory'); sys.exit(1)"]
    engine = ExportEngine()
    feed = _JobFeed(total_us=3_000)
    paths = [tmp_path / f"m{i}.mp4" for i in range(3)]
    for i, path in enumerate(paths):
        feed.add(_Job(fail, path, 1_000, writer(path), f"morceau {i}"))
    feed.close()
    engine._run_job_feed(feed, None, None, 0, 100, "test", 2)        # noqa: SLF001
    assert feed.error is None
    assert all(p.is_file() for p in paths)
    assert feed.card_disabled and all(job.software for job in feed.jobs)
    report = feed.report()
    assert report["jobs"] == 3 and report["card_disabled"]
    # Sans repli : l'erreur remonte avec le détail.
    feed = _JobFeed(total_us=1_000)
    feed.add(_Job(fail, tmp_path / "z.mp4", 1_000, None, "morceau 0"))
    feed.close()
    engine._run_job_feed(feed, None, None, 0, 100, "test", 1)        # noqa: SLF001
    assert feed.error is not None and "Cannot allocate memory" in str(feed.error)


def test_export_window_blocks_editing_while_busy():
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from cuvio.ui.export_queue_window import ExportQueueWindow

    QApplication.instance() or QApplication([])

    class Queue:
        busy = True
        jobs: list = []
        running = None
        from PySide6.QtCore import QObject, Signal

    class _Q(Queue.QObject):
        jobAdded = Queue.Signal(str)
        jobChanged = Queue.Signal(str)
        jobRemoved = Queue.Signal(str)
        busy = True
        jobs: list = []
        running = None

        def clear_finished(self):
            pass

    queue = _Q()
    window = ExportQueueWindow(queue)
    window.set_exclusive(True)
    assert window.windowModality() == Qt.WindowModality.ApplicationModal
    assert not window.close_button.isEnabled()
    window.reject()
    assert window.isVisible()                                   # Échap ne ferme pas
    queue.busy = False
    window.set_exclusive(False)
    assert window.windowModality() == Qt.WindowModality.NonModal
    window.hide()


def test_punch_zoom_clips_are_not_reduced_on_the_card():
    from types import SimpleNamespace

    from cuvio.core.keyframes import PropertyKeyframe
    from cuvio.engines.export_engine import _gpu_export_blocked

    from test_export_carte_v0152 import _project

    clip = _project().timeline.clips[0]
    assert not _gpu_export_blocked(clip)
    clip.property_keyframes["scale_percent"] = [PropertyKeyframe(0, 112.0, "ease_out:70"),
                                                PropertyKeyframe(300_000, 100.0, "linear")]
    assert _gpu_export_blocked(clip)                          # zoom punch : voie habituelle
    assert SimpleNamespace  # noqa: B018


def test_subtitle_cache_is_not_pruned_while_parts_still_encode(tmp_path):
    import os
    import time

    from cuvio.services.subtitle_track_cache import SubtitleTrackVideoCache

    cache = SubtitleTrackVideoCache(tmp_path)
    for index in range(9):
        path = tmp_path / f"t{index}.mov"
        path.write_bytes(b"x")
        os.utime(path, (time.time() + index, time.time() + index))
    cache.prune(limit=12)
    assert len(list(tmp_path.glob("*.mov"))) == 9
    cache.prune(limit=6)
    assert len(list(tmp_path.glob("*.mov"))) == 6


def test_sequence_takes_the_majority_format_and_no_huge_zoom(tmp_path):
    from cuvio.core.models.media import MediaAsset
    from test_temps_visibles_v0152 import _music_controller

    controller = _music_controller(tmp_path)
    media = controller.project.media
    for name, (w, h) in {"land": (3840, 2160), "tall": (2160, 3840), "four3": (2880, 2160)}.items():
        media[name] = MediaAsset(id=name, filename=f"{name}.mp4", fps_numerator=30,
                                 fps_denominator=1, source_path=str(tmp_path / name),
                                 duration_us=60_000_000, width=w, height=h, has_video=True,
                                 has_audio=False)
    order = ["land", "tall", "tall", "tall", "land"]
    shots = [me.PlannedShot(i * 2.0, (i + 1) * 2.0, 0.5, m, 1.0 + i * 5) for i, m in enumerate(order)]
    plan = me.MusicEditPlan(0.0, 10.0, shots, "auto", 60.0, 4.0, 9.0, False)
    controller.create_music_edit("m", plan)
    settings = controller.project.settings
    assert (settings.width, settings.height) == (2160, 3840)          # vertical : la majorité
    clips = sorted((c for c in controller.project.timeline.clips if c.track == 0),
                   key=lambda c: c.timeline_start_us)
    assert clips[0].scale_percent == 100.0 and clips[0].effects[0].kind == "fond_flou"
    assert all(c.scale_percent <= 160.0 for c in clips)
    # Format proche (4:3 dans du 16:9) : léger recadrage, pas de fond flou.
    controller = _music_controller(tmp_path)
    controller.project.media.update({k: media[k] for k in ("land", "four3")})
    shots = [me.PlannedShot(i * 2.0, (i + 1) * 2.0, 0.5, m, 1.0 + i * 5)
             for i, m in enumerate(["land", "land", "four3"])]
    controller.create_music_edit("m", me.MusicEditPlan(0.0, 6.0, shots, "auto", 60.0, 4.0, 9.0, False))
    four3 = max((c for c in controller.project.timeline.clips if c.track == 0),
                key=lambda c: c.timeline_start_us)
    assert 130.0 < four3.scale_percent < 140.0 and not four3.effects


def test_vfr_phone_average_gets_a_standard_rate():
    from cuvio.services.media_library import normalized_sequence_rate as rate

    assert rate(10242000, 374530) == (30000, 1001)            # 27,35 i/s (Clément)
    assert rate(2368, 100) == (24000, 1001)
    assert rate(2583, 100) == (25, 1)
    assert rate(48, 1) == (48, 1) and rate(90, 1) == (90, 1)   # choix délibérés


def test_odd_frame_rate_still_exports_in_parts():
    from types import SimpleNamespace

    from cuvio.core.models import Project, TimelineClip
    from cuvio.core.models.media import MediaAsset
    from cuvio.engines.segment_export import plan_segments

    project = Project()
    project.settings.fps_numerator, project.settings.fps_denominator = 10242000, 374530
    project.media["m"] = MediaAsset.from_dict({
        "id": "m", "source_path": __file__, "filename": "m.mp4", "duration_us": 120_000_000,
        "width": 1920, "height": 1080, "fps_numerator": 30, "fps_denominator": 1,
        "has_video": True})
    for k in range(20):
        project.timeline.clips.append(TimelineClip(
            id=f"c{k}", media_id="m", timeline_start_us=k * 1_500_000,
            source_in_us=k * 2_000_000, source_out_us=k * 2_000_000 + 1_500_000))
    settings = SimpleNamespace(
        audio_only=False, video_only=False, video_codec="h264", container="mp4",
        key="discord", fit_mode="fit", fps_numerator=10242000, fps_denominator=374530,
        has_range=False, range_start_us=0, range_end_us=0)
    segments = plan_segments(project, settings, 3)
    assert segments and len(segments) >= 3                    # avant : None → export d'un bloc


def test_landscape_rush_in_a_vertical_edit_gets_a_blurred_background(tmp_path):
    from cuvio.core.models.media import MediaAsset
    from test_temps_visibles_v0152 import _music_controller

    controller = _music_controller(tmp_path)
    project = controller.project
    project.settings.width, project.settings.height = 1080, 1920
    project.settings.format_auto = False
    for name, (w, h) in {"land": (1920, 1080), "tall": (1080, 1920)}.items():
        path = tmp_path / f"{name}.mp4"
        path.write_bytes(b"x")
        project.media[name] = MediaAsset(id=name, filename=f"{name}.mp4", fps_numerator=30,
                                         fps_denominator=1, source_path=str(path),
                                         duration_us=10_000_000, width=w, height=h,
                                         has_video=True, has_audio=False)
    controller.add_media_at("tall", None)
    controller.add_media_at("land", None)
    clips = sorted(project.timeline.clips, key=lambda c: c.timeline_start_us)
    assert clips[0].effects == []
    assert [e.kind for e in clips[1].effects] == ["fond_flou"]
    controller.auto_background_blur = False
    controller.add_media_at("land", None)
    last = max(project.timeline.clips, key=lambda c: c.timeline_start_us)
    assert last.effects == []
