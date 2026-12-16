"""V0.15.2 : temps de la musique gardés dans la séquence et aimant."""
from cuvio.core.models.timeline import Timeline
from cuvio.services import music_edit as me


def test_beat_grid_round_trips_and_is_omitted_when_empty():
    assert "beat_grid_us" not in Timeline().to_dict()
    t = Timeline(beat_grid_us=[0, 500_000], beat_strong_us=[0])
    again = Timeline.from_dict(t.to_dict())
    assert again.beat_grid_us == [0, 500_000] and again.beat_strong_us == [0]
    assert Timeline.from_dict({"beat_grid_us": "x"}).beat_grid_us == []


def test_plan_carries_the_beats():
    music = me.MusicAnalysis(20.0, [i * 0.5 for i in range(40)], 120.0, 1, [0.5] * 40)
    rushes = [me.RushAnalysis("r", "r.mp4", 60.0, 2.0, [0.5] * 120, [0.5] * 120,
                              [(0.0, 60.0)]) for _ in range(1)]
    plan = me.plan_music_edit(music, rushes, whole_music=True)
    assert plan.beats and plan.strong_beats
    assert all(b in plan.beats for b in plan.strong_beats)


def test_other_moment_from_the_timeline(tmp_path, monkeypatch):
    from unittest import mock
    from PySide6.QtWidgets import QApplication
    from cuvio.controllers.app_controller import AppController
    from cuvio.core.models import TimelineClip
    from cuvio.core.models.media import MediaAsset

    QApplication.instance() or QApplication([])
    monkeypatch.setattr(me, "_cache_dir", lambda: tmp_path)
    playback = mock.MagicMock()
    playback.timeline_position_us = 0
    controller = AppController(playback)
    project = controller.project
    for name in ("a", "b"):
        f = tmp_path / f"{name}.mp4"
        f.write_bytes(b"x" * 10)
        project.media[name] = MediaAsset(
            id=name, filename=f"{name}.mp4", fps_numerator=30, fps_denominator=1,
            source_path=str(f), duration_us=30_000_000, width=1920, height=1080,
            has_video=True, has_audio=False)
        rush = me.RushAnalysis(name, f"{name}.mp4", 30.0, 2.0, [0.5] * 60, [0.5] * 60,
                               [(0.0, 30.0)])
        me.save_cached_rush(project.media[name], rush)
    project.timeline.clips.append(TimelineClip(
        id="c", media_id="a", timeline_start_us=0, source_in_us=0, source_out_us=2_000_000,
        track=0))
    assert controller.swap_clip_moment("c")
    clip = project.timeline.clips[0]
    assert clip.media_id == "a" and clip.source_in_us != 0 and clip.duration_us == 2_000_000
    assert controller.swap_clip_moment("c", other_rush=True)
    assert project.timeline.clips[0].media_id == "b"
    controller.history.undo() if hasattr(controller, "history") else None


def _music_controller(tmp_path):
    from unittest import mock
    from PySide6.QtWidgets import QApplication
    from cuvio.controllers.app_controller import AppController
    from cuvio.core.models.media import MediaAsset

    QApplication.instance() or QApplication([])
    playback = mock.MagicMock()
    playback.timeline_position_us = 0
    controller = AppController(playback)
    project = controller.project
    for name, image in (("v", False), ("p", True)):
        project.media[name] = MediaAsset(
            id=name, filename=f"{name}.mp4", fps_numerator=30, fps_denominator=1,
            source_path=str(tmp_path / name), duration_us=60_000_000, width=1920, height=1080,
            has_video=True, has_audio=False, media_kind="image" if image else "video")
    music = MediaAsset(id="m", filename="m.wav", fps_numerator=30, fps_denominator=1,
                       source_path=str(tmp_path / "m"), duration_us=30_000_000, width=0, height=0, has_audio=True,
                       has_video=False)
    project.media["m"] = music
    return controller


def test_music_edit_adds_beat_transitions_and_animated_photos(tmp_path):
    controller = _music_controller(tmp_path)
    shots = [me.PlannedShot(i * 2.0, (i + 1) * 2.0, 0.9 if i % 2 else 0.3,
                            "p" if i == 1 else "v", 5.0 + i * 10) for i in range(5)]
    plan = me.MusicEditPlan(0.0, 10.0, shots, "auto", 60.0, 4.0, 9.0, False,
                            beats=[i * 0.5 for i in range(20)],
                            strong_beats=[i * 2.0 for i in range(5)])
    controller.create_music_edit("m", plan, transitions="auto", ken_burns=True)
    timeline = controller.project.timeline
    assert timeline.beat_strong_us
    # V0.15.3 : doux = fondu enchaîné ; fort = flash (image entrante très claire).
    assert timeline.transitions and {t.kind for t in timeline.transitions} == {"crossfade"}
    flashed = [c for c in timeline.clips if "exposure_ev" in c.property_keyframes]
    assert flashed and flashed[0].property_keyframes["exposure_ev"][0].value == 3.0
    assert flashed[0].property_keyframes["exposure_ev"][-1].value == 0.0
    photo = next(c for c in timeline.clips if c.media_id == "p")
    keys = photo.property_keyframes["scale_percent"]
    assert keys[0].value != keys[-1].value
    controller.create_music_edit("m", plan, transitions="")
    assert not controller.project.timeline.transitions


def test_flash_mode_and_energy_estimate(tmp_path):
    controller = _music_controller(tmp_path)
    shots = [me.PlannedShot(i * 2.0, (i + 1) * 2.0, 0.3, "v", 5.0 + i * 10) for i in range(4)]
    plan = me.MusicEditPlan(0.0, 8.0, shots, "auto", 60.0, 4.0, 9.0, False,
                            beats=[i * 0.5 for i in range(16)],
                            strong_beats=[i * 2.0 for i in range(4)])
    controller.create_music_edit("m", plan, transitions="flash")
    timeline = controller.project.timeline
    assert not timeline.transitions
    assert sum("exposure_ev" in c.property_keyframes for c in timeline.clips) == 3
    clip = next(c for c in timeline.clips if c.track == 0)
    clip.source_out_us = clip.source_in_us + 4_000_000    # 8 temps : passage calme
    assert controller._shot_energy(clip) < 0.2
    clip.source_out_us = clip.source_in_us + 500_000      # 1 temps : passage fort
    assert controller._shot_energy(clip) > 0.9


def test_beat_magnet_is_weaker_than_clip_edges():
    from PySide6.QtWidgets import QApplication
    from cuvio.core.models import Project
    from cuvio.ui.timeline_view import TimelineView

    QApplication.instance() or QApplication([])
    view = TimelineView.__new__(TimelineView)
    view.project = Project()
    view.project.timeline.beat_grid_us = [0, 500_000, 1_000_000]
    view.pixels_per_second = 100.0
    assert view._beat_snap(530_000) == 500_000       # 3 px
    assert view._beat_snap(580_000) is None          # 8 px : libre
