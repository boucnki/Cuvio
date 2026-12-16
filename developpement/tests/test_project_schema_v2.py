from __future__ import annotations

import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from cuvio.core.exceptions import ProjectFormatError
from cuvio.core.models import Project
from cuvio.core.project_schema import migrate_project_payload
from cuvio.services.project_manager import ProjectManager


def legacy_v1_payload() -> dict:
    return {
        "schema_version": 1,
        "application_version": "0.4.5.32.9",
        "project": {
            "id": "legacy-project",
            "name": "Projet visuel V1",
            "created_at": "2026-09-20T10:00:00+00:00",
            "modified_at": "2026-09-20T10:00:00+00:00",
            "settings": {
                "width": 1920,
                "height": 1080,
                "fps_numerator": 25,
                "fps_denominator": 1,
                "audio_sample_rate": 48000,
            },
        },
        "media": [],
        "timeline": {
            "clips": [],
            "transitions": [],
            "video_track_count": 2,
            "audio_track_count": 1,
            "track_states": {
                "0": {"locked": False, "muted": False, "solo": False, "visible": True, "graphic": False},
                "1": {"locked": False, "muted": False, "solo": False, "visible": True, "graphic": True},
                "2": {"locked": False, "muted": False, "solo": False, "visible": True, "graphic": False},
            },
        },
        "subtitles": [],
        "subtitle_timeline_signature": "",
    }


def populated_legacy_v1_payload() -> dict:
    payload = legacy_v1_payload()
    payload["media"] = [
        {
            "id": "media-a",
            "source_path": "C:/missing/source-a.mp4",
            "filename": "source-a.mp4",
            "duration_us": 4_000_000,
            "width": 1920,
            "height": 1080,
            "fps_numerator": 25,
            "fps_denominator": 1,
            "video_codec": "h264",
            "audio_codec": "aac",
            "has_audio": True,
            "has_video": True,
            "relative_path": "source-a.mp4",
        }
    ]
    payload["timeline"]["clips"] = [
        {
            "id": "clip-a",
            "media_id": "media-a",
            "timeline_start_us": 0,
            "source_in_us": 0,
            "source_out_us": 2_000_000,
            "track": 0,
            "position_x": 120.0,
            "position_y": -45.0,
            "scale_percent": 112.5,
            "rotation_degrees": 3.0,
            "opacity_percent": 87.0,
        },
        {
            "id": "clip-b",
            "media_id": "media-a",
            "timeline_start_us": 2_000_000,
            "source_in_us": 2_000_000,
            "source_out_us": 4_000_000,
            "track": 0,
        },
    ]
    payload["timeline"]["transitions"] = [
        {
            "id": "transition-a-b",
            "kind": "crossfade",
            "outgoing_clip_id": "clip-a",
            "incoming_clip_id": "clip-b",
            "duration_us": 800_000,
            "alignment": "center",
            "easing": "smooth",
            "recipe_parameters": {},
            "random_seed": 1234,
        }
    ]
    return payload


class ProjectSchemaV2Tests(unittest.TestCase):
    def test_v1_migration_changes_only_v2_contract_fields(self) -> None:
        source = legacy_v1_payload()
        untouched = deepcopy(source)
        migrated, report = migrate_project_payload(source)

        self.assertEqual(source, untouched)
        self.assertTrue(report.migrated)
        self.assertEqual(report.applied_steps, ("v1->v2",))
        self.assertEqual(migrated["schema_version"], 2)
        self.assertEqual(migrated["required_features"], [])
        self.assertEqual(migrated["timeline"]["title_clips"], [])

        del migrated["required_features"]
        del migrated["timeline"]["title_clips"]
        migrated["schema_version"] = 1
        self.assertEqual(migrated, source)

    def test_migration_is_idempotent(self) -> None:
        migrated, _ = migrate_project_payload(legacy_v1_payload())
        second, report = migrate_project_payload(migrated)
        self.assertEqual(second, migrated)
        self.assertFalse(report.migrated)
        self.assertEqual(report.applied_steps, ())

    def test_unversioned_historical_project_is_treated_as_v1(self) -> None:
        source = legacy_v1_payload()
        del source["schema_version"]
        migrated, report = migrate_project_payload(source)
        self.assertEqual(report.source_version, 1)
        self.assertEqual(migrated["schema_version"], 2)

    def test_future_schema_is_rejected(self) -> None:
        source = legacy_v1_payload()
        source["schema_version"] = 99
        with self.assertRaises(ProjectFormatError):
            migrate_project_payload(source)

    def test_unknown_required_feature_is_rejected(self) -> None:
        source, _ = migrate_project_payload(legacy_v1_payload())
        source["required_features"] = ["future_unknown_feature"]
        with self.assertRaises(ProjectFormatError):
            migrate_project_payload(source)

    def test_project_round_trip_promotes_reserved_title_records(self) -> None:
        source, _ = migrate_project_payload(legacy_v1_payload())
        source["timeline"]["title_clips"] = [{"id": "reserved-title"}]
        project = Project.from_dict(source)
        self.assertEqual(project.timeline.title_clips[0].id, "reserved-title")
        payload = project.to_dict()
        self.assertEqual(payload["timeline"]["title_clips"][0]["id"], "reserved-title")
        self.assertIn("native_titles", payload["required_features"])
        self.assertIn("native_title_styles_v2", payload["required_features"])

    def test_project_manager_opens_v1_and_saves_v2(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            legacy_path = root / "legacy.cuvio.json"
            legacy_path.write_text(
                json.dumps(legacy_v1_payload(), ensure_ascii=False),
                encoding="utf-8",
            )
            manager = ProjectManager()
            project = manager.load(legacy_path)
            self.assertEqual(project.name, "Projet visuel V1")
            self.assertEqual(project.timeline.track_state(1).graphic, True)

            saved = manager.save(project, root / "migrated.cuvio.json")
            payload = json.loads(saved.read_text(encoding="utf-8"))
            self.assertEqual(payload["schema_version"], 2)
            self.assertEqual(payload["timeline"]["title_clips"], [])

    def test_damaged_v2_structure_is_reported_as_a_project_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "damaged.cuvio.json"
            damaged, _ = migrate_project_payload(legacy_v1_payload())
            damaged["project"] = []
            path.write_text(json.dumps(damaged), encoding="utf-8")
            with self.assertRaisesRegex(ProjectFormatError, "endommagé"):
                ProjectManager().load(path)

    def test_overflowing_title_integer_is_reported_as_a_project_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "overflow.cuvio.json"
            damaged, _ = migrate_project_payload(legacy_v1_payload())
            damaged["timeline"]["title_clips"] = [
                {"id": "bad-title", "timeline_start_us": 1e309}
            ]
            path.write_text(json.dumps(damaged), encoding="utf-8")
            with self.assertRaisesRegex(ProjectFormatError, "endommagé"):
                ProjectManager().load(path)

    def test_populated_v1_has_identical_visual_state_after_migration(self) -> None:
        source = populated_legacy_v1_payload()
        migrated, _ = migrate_project_payload(source)
        legacy_project = Project.from_dict(source)
        migrated_project = Project.from_dict(migrated)

        self.assertEqual(
            [clip.to_dict() for clip in legacy_project.timeline.sorted_clips()],
            [clip.to_dict() for clip in migrated_project.timeline.sorted_clips()],
        )
        self.assertEqual(
            [item.to_dict() for item in legacy_project.timeline.transitions],
            [item.to_dict() for item in migrated_project.timeline.transitions],
        )
        self.assertEqual(
            {
                track: legacy_project.timeline.track_state(track).to_dict()
                for track in legacy_project.timeline.active_track_ids
            },
            {
                track: migrated_project.timeline.track_state(track).to_dict()
                for track in migrated_project.timeline.active_track_ids
            },
        )


if __name__ == "__main__":
    unittest.main()
