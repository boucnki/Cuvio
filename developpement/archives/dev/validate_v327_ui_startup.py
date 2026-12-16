"""Structural regression checks for the V32.7 Windows hotfix.

The CI container has no Qt runtime, so the real interaction remains part of
VALIDATION_V32_WINDOWS.cmd.  These checks ensure the two exact regressions
reported from Windows cannot silently return during packaging.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TIMELINE = ROOT / "src/cutdeck/ui/timeline_view.py"
WINDOW = ROOT / "src/cutdeck/ui/main_window.py"
PLAYBACK = ROOT / "src/cutdeck/infrastructure/live_playback_backend.py"


def method(tree: ast.AST, class_name: str, method_name: str) -> ast.FunctionDef:
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            for child in node.body:
                if isinstance(child, ast.FunctionDef) and child.name == method_name:
                    return child
    raise AssertionError(f"{class_name}.{method_name} introuvable")


def class_constant(tree: ast.AST, class_name: str, constant_name: str) -> int:
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            for child in node.body:
                if not isinstance(child, ast.Assign):
                    continue
                if any(
                    isinstance(target, ast.Name) and target.id == constant_name
                    for target in child.targets
                ):
                    return int(ast.literal_eval(child.value))
    raise AssertionError(f"{class_name}.{constant_name} introuvable")


timeline_source = TIMELINE.read_text(encoding="utf-8")
window_source = WINDOW.read_text(encoding="utf-8")
playback_source = PLAYBACK.read_text(encoding="utf-8")
timeline_tree = ast.parse(timeline_source)
window_tree = ast.parse(window_source)
playback_tree = ast.parse(playback_source)

transition_handler = method(window_tree, "MainWindow", "_transition_selected")
handler_calls = {
    ast.unparse(node.func)
    for node in ast.walk(transition_handler)
    if isinstance(node, ast.Call)
}
assert not any(call.endswith("select_clip_ids") for call in handler_calls), (
    "Le callback transition réintroduit la désélection Qt réentrante"
)

select_transition = ast.unparse(method(timeline_tree, "TimelineView", "select_transition"))
rebuild = ast.unparse(method(timeline_tree, "TimelineView", "rebuild"))
selection_changed = ast.unparse(method(timeline_tree, "TimelineView", "_on_selection_changed"))
assert "blockSignals(True)" in select_transition
assert "tuple(scene.items())" in select_transition
assert "self._scene_rebuilding = True" in rebuild
assert "if self._scene_rebuilding" in selection_changed

video_frames = class_constant(playback_tree, "LiveVideoWorker", "PREBUFFER_FRAMES")
video_us = class_constant(playback_tree, "LiveVideoWorker", "PREBUFFER_US")
audio_ms = class_constant(playback_tree, "LiveAudioWorker", "PREBUFFER_MS")
assert 1 <= video_frames <= 2, video_frames
assert video_us <= 100_000, video_us
assert audio_ms <= 100, audio_ms

report = {
    "version": "0.4.5.32.7",
    "status": "PASS_UI_LIFETIME_AND_FAST_START",
    "qt_selection_transaction": True,
    "reentrant_clip_deselection_removed": True,
    "scene_rebuild_guard": True,
    "video_prebuffer_frames": video_frames,
    "video_prebuffer_us": video_us,
    "audio_prebuffer_ms": audio_ms,
}
print(json.dumps(report, ensure_ascii=False, indent=2))
