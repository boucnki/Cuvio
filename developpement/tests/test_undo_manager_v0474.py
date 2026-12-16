from __future__ import annotations

import unittest

from cuvio.core.models import Project
from cuvio.core.models.media import MediaAsset
from cuvio.engines.timeline_engine import TimelineEngine
from cuvio.services.undo_manager import UndoManager


def _snapshot(value: int) -> dict:
    return {"value": value, "payload": "x" * 32}


class UndoManagerTests(unittest.TestCase):
    def test_undo_then_redo_restores_snapshots(self) -> None:
        history = UndoManager()
        history.record("A", _snapshot(0), _snapshot(1))
        history.record("B", _snapshot(1), _snapshot(2))
        self.assertEqual(history.undo(), ("B", _snapshot(1)))
        self.assertEqual(history.undo(), ("A", _snapshot(0)))
        self.assertIsNone(history.undo())
        self.assertEqual(history.redo(), ("A", _snapshot(1)))
        self.assertEqual(history.redo(), ("B", _snapshot(2)))
        self.assertIsNone(history.redo())

    def test_new_action_clears_redo(self) -> None:
        history = UndoManager()
        history.record("A", _snapshot(0), _snapshot(1))
        history.undo()
        self.assertTrue(history.can_redo)
        history.record("C", _snapshot(0), _snapshot(5))
        self.assertFalse(history.can_redo)
        self.assertEqual(history.undo_label, "C")

    def test_no_op_is_not_recorded(self) -> None:
        history = UndoManager()
        history.record("Rien", _snapshot(3), _snapshot(3))
        self.assertFalse(history.can_undo)

    def test_limit_drops_oldest_entries(self) -> None:
        history = UndoManager(limit=3)
        for index in range(10):
            history.record(str(index), _snapshot(index), _snapshot(index + 1))
        labels = []
        while (entry := history.undo()) is not None:
            labels.append(entry[0])
        self.assertEqual(labels, ["9", "8", "7"])

    def test_memory_budget_is_enforced(self) -> None:
        history = UndoManager(limit=1000, max_bytes=4_000)
        import os
        for index in range(50):
            noise = os.urandom(600).hex()  # incompressible
            history.record(str(index), {"n": noise, "i": index}, {"n": noise, "i": index + 1})
        self.assertLessEqual(history.memory_bytes, 4_000)
        self.assertTrue(history.can_undo)

    def test_real_timeline_edit_round_trip(self) -> None:
        project = Project()
        media = MediaAsset(
            id="m", source_path="/m.mp4", filename="m.mp4", duration_us=8_000_000,
            width=1920, height=1080, fps_numerator=30,
        )
        project.media[media.id] = media
        engine = TimelineEngine(project.timeline)
        history = UndoManager()
        before = project.to_dict()
        clip = engine.insert_media(media)
        engine.split_clip(clip.id, 3_000_000)
        after = project.to_dict()
        history.record("Couper", before, after)
        _, restored = history.undo()
        self.assertEqual(Project.from_dict(restored).timeline.clips, [])
        _, redone = history.redo()
        self.assertEqual(len(Project.from_dict(redone).timeline.clips), 2)


if __name__ == "__main__":
    unittest.main()
