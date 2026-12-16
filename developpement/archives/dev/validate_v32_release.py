from __future__ import annotations

"""CutDeck V0.4.5.32.7 release-quality validation.

The suite is intentionally UI-independent: it validates the transition timing
contract, package isolation, project round-trip, undo/redo semantics, native
renderer/fallback parity and (when FFmpeg is available) a real mixed-codec
export. Windows-specific D3D11/WARP observations are reported separately rather
than fabricated when the suite runs on another OS.
"""

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import zipfile

PARSER = argparse.ArgumentParser(description="Validation CutDeck V0.4.5.32.7")
PARSER.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
PARSER.add_argument("--library", type=Path, default=None, help="Bibliothèque native ABI 8 pour ce système")
PARSER.add_argument("--skip-export", action="store_true", help="Ignore la recette FFmpeg H.264/H.265")
PARSER.add_argument("--report", type=Path, default=None)
ARGS = PARSER.parse_args()
ROOT = ARGS.root.resolve()
if not (ROOT / "src").is_dir():
    raise SystemExit(f"Racine CutDeck invalide : {ROOT}")
sys.path.insert(0, str(ROOT / "src"))

from cutdeck import __version__
from cutdeck.core.models import Project, ProjectSettings, MediaAsset, TimelineClip
from cutdeck.core.models.transition import TimelineTransition
from cutdeck.core.transition_contract import (
    canonical_transition_frame_count,
    canonical_transition_frame_index,
    canonical_transition_frame_time_us,
    canonical_transition_progress,
    transition_temporal_contract,
)
from cutdeck.core.transition_library import CATEGORIES, library_items, library_families
from cutdeck.core.transition_package import TransitionPackageRegistry
from cutdeck.engines.timeline_engine import TimelineEngine
from cutdeck.engines.transition_runtime.compositor import (
    NativeLibraryCompositor,
    OpenCVTransitionCompositor,
)
from cutdeck.engines.transition_runtime.creative_compositor import CreativeGraphCompositor
from cutdeck.engines.transition_runtime.runtime import TransitionRuntime
from cutdeck.engines.native_transition_playback import NativeTransitionStream, _PrecomputedFrameStore
from cutdeck.engines.export_engine import ExportEngine, ExportSettings
from cutdeck.infrastructure.ffmpeg_tools import FFmpegTools
from cutdeck.services.project_manager import ProjectManager
from cutdeck.services.undo_manager import UndoManager


def ok(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def native_library() -> Path | None:
    if ARGS.library:
        return ARGS.library.resolve()
    if os.name == "nt":
        candidate = ROOT / "resources" / "native" / "cutdeck_transition_compositor.dll"
        return candidate if candidate.is_file() else None
    for candidate in (
        ROOT / "build" / "libcutdeck_transition_compositor.so",
        ROOT / "libcutdeck_transition_compositor.so",
    ):
        if candidate.is_file():
            return candidate
    return None


def make_model_project(media_paths: tuple[Path, Path] | None = None) -> Project:
    p = Project(
        name="V32 QA",
        settings=ProjectSettings(width=640, height=360, fps_numerator=25, fps_denominator=1),
    )
    paths = media_paths or (Path("qa_a.mp4"), Path("qa_b.mp4"))
    p.media = {
        "a": MediaAsset(
            id="a", source_path=str(paths[0]), filename=paths[0].name,
            duration_us=3_000_000, width=320, height=180,
            fps_numerator=25, fps_denominator=1, video_codec="h264",
            has_audio=False, has_video=True,
        ),
        "b": MediaAsset(
            id="b", source_path=str(paths[1]), filename=paths[1].name,
            duration_us=3_000_000, width=640, height=360,
            fps_numerator=30, fps_denominator=1, video_codec="hevc",
            has_audio=False, has_video=True,
        ),
    }
    p.timeline.clips = [
        TimelineClip(
            id="c1", media_id="a", timeline_start_us=0,
            source_in_us=500_000, source_out_us=2_500_000, track=0,
        ),
        TimelineClip(
            id="c2", media_id="b", timeline_start_us=2_000_000,
            source_in_us=500_000, source_out_us=2_500_000, track=0,
        ),
    ]
    return p


def run(command: list[str], *, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command, cwd=cwd, check=True, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )


report: dict[str, object] = {
    "version": __version__,
    "platform": sys.platform,
    "python": sys.version.split()[0],
    "tests": {},
    "manual_windows_matrix": [],
}
tests: dict[str, object] = report["tests"]  # type: ignore[assignment]
ok(__version__ == "0.4.5.32.7", f"Version inattendue : {__version__}")

# 1) Definitive library: no new package and stable curation.
registry = TransitionPackageRegistry((ROOT / "resources" / "transition_packages",))
packages = registry.packages()
ok(not registry.errors, f"Packages invalides : {registry.errors}")
ok(len(packages) == 43, f"43 packages attendus, {len(packages)} trouvés")
items = library_items()
ok(len(items) == 54, f"54 transitions visibles attendues, {len(items)}")
counts = Counter(item.category for item in items)
ok(set(counts) == set(CATEGORIES), f"Catégories incohérentes : {counts}")
families = library_families(items)
ok(len(families) == 18, f"18 familles attendues, {len(families)} trouvées")
family_kinds = [item.kind for family in families for item in family.items]
ok(len(family_kinds) == 54, f"54 entrées familiales attendues, {len(family_kinds)}")
ok(len(set(family_kinds)) == 54, "Une transition est présente dans plusieurs familles")
ok(set(family_kinds) == {item.kind for item in items}, "Familles incomplètes")
tests["library"] = {
    "packages": len(packages), "visible": len(items), "families": len(families),
    "categories": dict(counts),
    "package_sha256": {p.source_path.name: sha256(p.source_path) for p in packages},
}

# 2) FPS/durations/alignments contract, including frame stepping and loop buckets.
fps_values = (24, 25, 30, 50, 60)
durations = (80_000, 800_000, 2_400_000, 10_000_000)
alignments = ("before", "center", "after")
contract_cases = 0
for fps in fps_values:
    for duration in durations:
        count = canonical_transition_frame_count(duration, fps, 1)
        ok(count >= 2, "Frame count < 2")
        times = [canonical_transition_frame_time_us(i, fps, 1) for i in range(count)]
        ok(all(b > a for a, b in zip(times, times[1:])), f"Temps non strictement croissants @ {fps}")
        for index, timestamp in enumerate(times):
            mapped = canonical_transition_frame_index(timestamp, duration, fps, 1)
            ok(mapped == index, f"Index->temps->index cassé @ {fps}: {index}->{mapped}")
        ok(canonical_transition_progress(0, count) == 0.0, "Début != 0")
        ok(canonical_transition_progress(count - 1, count) == 1.0, "Fin != 1")
        for alignment in alignments:
            contract = transition_temporal_contract("smooth_push", alignment)
            window = contract.window(5_000_000, duration)
            ok(window.duration_us == duration, "Durée de fenêtre incorrecte")
            if alignment == "before":
                ok(window.end_us == 5_000_000, "Alignement before incorrect")
            elif alignment == "after":
                ok(window.start_us == 5_000_000, "Alignement after incorrect")
            else:
                ok(window.start_us < 5_000_000 < window.end_us, "Alignement center incorrect")
            contract_cases += 1
tests["timing_contract"] = {
    "fps": list(fps_values), "durations_us": list(durations),
    "alignments": list(alignments), "cases": contract_cases,
}

# 3) Replacement, one transition/cut, undo/redo.
p = make_model_project()
engine = TimelineEngine(p.timeline)
t1 = engine.add_transition(p, "smooth_push", "c1", "c2", 400_000, alignment="center")
first_id, first_duration = t1.id, t1.duration_us
before_replace = p.to_dict()
t2 = engine.add_transition(p, "whip_pan", "c1", "c2", 900_000, alignment="after")
ok(t2.id == first_id, "Le remplacement a créé une seconde transition")
ok(len(p.timeline.transitions) == 1, "Plus d'une transition sur la coupe")
ok(t2.duration_us == first_duration, "La durée n'a pas été conservée au remplacement")
after_replace = p.to_dict()
history = UndoManager()
history.record("Remplacer transition", before_replace, after_replace)
undo = history.undo(); ok(undo is not None, "Undo absent")
restored = Project.from_dict(undo[1])  # type: ignore[index]
ok(restored.timeline.transitions[0].kind == "smooth_push", "Undo transition incorrect")
redo = history.redo(); ok(redo is not None, "Redo absent")
redone = Project.from_dict(redo[1])  # type: ignore[index]
ok(redone.timeline.transitions[0].kind == "whip_pan", "Redo transition incorrect")
tests["replacement_undo_redo"] = True

# 3b) Timeline-engine alignments are exercised, not only the pure contract.
alignment_actual = {}
for requested in ("before", "center", "after"):
    pa = make_model_project()
    ta = TimelineEngine(pa.timeline).add_transition(
        pa, "smooth_push", "c1", "c2", 400_000, alignment=requested
    )
    ok(ta.alignment == requested, f"Alignement {requested} modifié en {ta.alignment}")
    alignment_actual[requested] = ta.duration_us
tests["timeline_alignments"] = alignment_actual

# 4) Project save/reopen, with application_version fixed to V32.
with tempfile.TemporaryDirectory(prefix="cutdeck-v32-project-") as td:
    d = Path(td)
    a_path, b_path = d / "qa_a.mp4", d / "qa_b.mp4"
    a_path.write_bytes(b"placeholder-a")
    b_path.write_bytes(b"placeholder-b")
    proj = make_model_project((a_path, b_path))
    TimelineEngine(proj.timeline).add_transition(proj, "smooth_push", "c1", "c2", 400_000, alignment="center")
    pm = ProjectManager()
    saved = pm.save(proj, d / "roundtrip.cutdeck.json")
    payload = json.loads(saved.read_text(encoding="utf-8"))
    ok(payload.get("application_version") == "0.4.5.32.7", "Mauvaise application_version")
    loaded = pm.load(saved)
    ok(len(loaded.timeline.transitions) == 1, "Transition perdue à la réouverture")
    ok(loaded.timeline.transitions[0].kind == "smooth_push", "Type modifié à la réouverture")
tests["save_reopen"] = True

# 5) One corrupt package must not poison the catalogue.
with tempfile.TemporaryDirectory(prefix="cutdeck-v32-package-") as td:
    d = Path(td)
    for package in packages:
        shutil.copy2(package.source_path, d / package.source_path.name)
    victim = d / packages[0].source_path.name
    victim.write_bytes(b"not-a-zip")
    isolated = TransitionPackageRegistry((d,))
    ok(len(isolated.packages()) == 42, "Un package corrompu a bloqué le registre")
    ok(len(isolated.errors) == 1, f"Erreur package non isolée : {isolated.errors}")
tests["package_failure_isolation"] = True

# 6) Renderer: native ABI8 when available + OpenCV fallback, exact endpoints,
# no transparent/fully-black surprise, no consecutive accidental duplicate.
lib = native_library()
try:
    fallback = CreativeGraphCompositor(OpenCVTransitionCompositor())
except ModuleNotFoundError:
    fallback = None
native = None
if lib is not None and lib.is_file():
    primitive = NativeLibraryCompositor(lib)
    ok(primitive.capabilities.abi_version == 8, "ABI native != 8")
    native = CreativeGraphCompositor(primitive)
    tests["native_backend"] = primitive.capabilities.backend
else:
    tests["native_backend"] = "not_available_on_this_host"

import numpy as np
w, h = 160, 90
a = np.empty((h, w, 4), dtype=np.uint8); b = np.empty_like(a)
y, x = np.mgrid[0:h, 0:w]
a[...,0] = (x * 255 // max(1, w - 1)); a[...,1] = 50; a[...,2] = (y * 180 // max(1, h - 1)); a[...,3] = 255
b[...,0] = 20; b[...,1] = (y * 255 // max(1, h - 1)); b[...,2] = 220; b[...,3] = 255
frame_a, frame_b = a.tobytes(), b.tobytes()
renderers = ([ ("fallback", fallback) ] if fallback is not None else []) + ([ ("native", native) ] if native is not None else [])
ok(bool(renderers), "Aucun renderer de transition disponible")
sequence_frames = 0
for name, renderer in renderers:
    for package in packages:
        program = package.compile(w, h, random_seed=0x32532)
        assets = package.load_assets()
        ok(renderer.render(program, frame_a, frame_b, 0.0, assets=assets) == frame_a, f"{name}/{package.id}: début != A")
        ok(renderer.render(program, frame_a, frame_b, 1.0, assets=assets) == frame_b, f"{name}/{package.id}: fin != B")
        previous = None
        for index in range(7):
            aa = a.copy(); bb = b.copy()
            aa[...,0] = (aa[...,0].astype(np.uint16) + index * 17).clip(0,255).astype(np.uint8)
            bb[...,1] = (bb[...,1].astype(np.uint16) + index * 13).clip(0,255).astype(np.uint8)
            out = renderer.render(program, aa.tobytes(), bb.tobytes(), index / 6.0, assets=assets)
            arr = np.frombuffer(out, dtype=np.uint8).reshape(h, w, 4)
            ok(int(arr[...,3].min()) >= 250, f"{name}/{package.id}: bord/alpha transparent")
            if index not in {0, 6}:
                ok(int(arr[...,:3].max()) > 0, f"{name}/{package.id}: écran noir complet")
            digest = hashlib.sha256(out).digest()
            ok(previous != digest, f"{name}/{package.id}: frame répétée {index}")
            previous = digest
            sequence_frames += 1
tests["render_sequences"] = {"frames": sequence_frames, "renderers": [name for name, _ in renderers]}

# 7) Runtime exact endpoints bypass cache/compositor entirely.
class BombCompositor:
    @property
    def capabilities(self):
        return SimpleNamespace(backend="bomb")
    def render(self, *args, **kwargs):
        raise AssertionError("Endpoint should not call compositor")
program = packages[0].compile(8, 8)
rt = TransitionRuntime(BombCompositor(), None)  # type: ignore[arg-type]
fa = bytes([10,20,30,255]) * 64; fb = bytes([200,100,50,255]) * 64
ok(rt.render_frame(program, fa, fb, frame_index=0, frame_count=5) == fa, "Endpoint A bypass cassé")
ok(rt.render_frame(program, fa, fb, frame_index=4, frame_count=5) == fb, "Endpoint B bypass cassé")
tests["endpoint_fast_path"] = True

# 8) V32.7 live-loop contract: the clocked path is random-access over a
# complete precomputed frame store. Re-requesting a frame or seeking backward
# must never advance/reopen a decoder because no side decoder is alive anymore.
def make_precomputed_stream(fps: int, duration_us: int = 1_000_000):
    count = canonical_transition_frame_count(duration_us, fps, 1)
    store = _PrecomputedFrameStore(4, count)
    for index in range(count):
        store.append(bytes([(index * 7 + 3) & 255, (index * 11 + 9) & 255, index & 255, 255]))
    store.validate_complete()
    stream = NativeTransitionStream.__new__(NativeTransitionStream)
    stream.stop_event = threading.Event()
    stream.transition = SimpleNamespace(duration_us=duration_us, id=f"t{fps}", kind="qa")
    stream.settings = SimpleNamespace(fps_numerator=fps, fps_denominator=1)
    stream.window_start_us = 0
    stream.frame_count = count
    stream._frames = store
    stream._cached_frames = None
    stream._prepare_lock = threading.Lock()
    stream.side_a = None
    stream.side_b = None
    stream.upper_overlay = None
    stream.rendered_frames = 0
    return stream, store, count

stream, store, count = make_precomputed_stream(30)
t5 = canonical_transition_frame_time_us(5, 30, 1)
r1 = stream.render_at(t5); r2 = stream.render_at(t5)
ok(r1 == r2, "Même frame pré-calculée non idempotente")
# A true backward seek is now O(1) and does not recreate any decoder.
r6 = stream.render_at(canonical_transition_frame_time_us(6, 30, 1))
r3 = stream.render_at(canonical_transition_frame_time_us(3, 30, 1))
ok(r6 != r3, "Seek arrière renvoie une frame erronée")
ok(stream._frames is store, "Seek arrière a remplacé le store pré-calculé")
stream.close()
tests["frame_step_loop_seek"] = "precomputed_random_access"

# 8b) Sequential playback clock at every release FPS.
fps_playback = {}
for fps in fps_values:
    st, st_store, count = make_precomputed_stream(fps)
    digests=[]
    for index in range(count):
        rendered=st.render_at(canonical_transition_frame_time_us(index,fps,1))
        digests.append(hashlib.sha256(rendered).digest())
    ok(all(a != b for a,b in zip(digests,digests[1:])), f"Répétition séquentielle @ {fps} fps")
    last = st.render_at(canonical_transition_frame_time_us(count-1,fps,1))
    ok(last == st.render_at(canonical_transition_frame_time_us(count-1,fps,1)), f"Polling instable @ {fps} fps")
    fps_playback[str(fps)] = count
    st.close()
tests["playback_fps"] = fps_playback

# 8c) Structural guard: V32.7 live Play must use the pre-rendered lossless
# package carriers inside the continuous FFmpeg graph. The legacy per-frame
# native transition path may remain for paused still-frame compatibility, but
# it must not be reachable from LiveVideoWorker._run_stream.
native_source = (ROOT / "src/cutdeck/engines/native_transition_playback.py").read_text(encoding="utf-8")
playback_source = (ROOT / "src/cutdeck/infrastructure/live_playback_backend.py").read_text(encoding="utf-8")
live_worker_source = playback_source.split("class LiveVideoWorker", 1)[1].split("class LiveAudioWorker", 1)[0]
live_preview_source = (ROOT / "src/cutdeck/services/live_preview_service.py").read_text(encoding="utf-8")
renderer_source = (ROOT / "src/cutdeck/engines/package_transition_renderer.py").read_text(encoding="utf-8")
render_plan_source = (ROOT / "src/cutdeck/engines/render_plan.py").read_text(encoding="utf-8")
transition_render_source = (ROOT / "src/cutdeck/engines/transition_render.py").read_text(encoding="utf-8")
ui_library_source = (ROOT / "src/cutdeck/ui/transition_library_widget.py").read_text(encoding="utf-8")
ui_inspector_source = (ROOT / "src/cutdeck/ui/clip_inspector_widget.py").read_text(encoding="utf-8")
video_monitor_source = (ROOT / "src/cutdeck/ui/video_monitor.py").read_text(encoding="utf-8")

ok("prepare_package_bridges=False" in live_worker_source, "Live Play peut encore bloquer sur un bridge")
ok("use_cached_package_bridges=True" in live_worker_source, "Live Play n'utilise pas le cache prêt")
ok("warm_package_transition_bridges" in live_preview_source, "Préparation asynchrone des bridges absente")
ok('playback_mode="lossless_transition_bridges"' in live_worker_source, "Journal bridge V32.7 absent")
ok("render_or_fallback" not in live_worker_source, "LiveVideoWorker utilise encore le remplacement Python frame par frame")
ok("NativeTransitionPlayback(" not in live_worker_source, "LiveVideoWorker recrée encore le moteur de transition latéral")
ok('"-vsync",' in live_preview_source and '"rawvideo"' in live_preview_source, "Sortie live sans vsync passthrough explicite")
ok("canonical_fps_filter(fps)" in live_preview_source, "Quantification CFR commune absente du preview")
ok("eof_action=round" in render_plan_source and "round=down" in render_plan_source, "Quantification EOF V32.7 absente")
ok("trim=duration={duration}" in live_preview_source, "Trim half-open après quantification absent")
ok("_BRIDGE_SCHEMA = 10" in renderer_source, "Schema de cache bridge V32.7 inattendu")
ok('"-vsync", "0"' in renderer_source, "Bridge RGBA peut encore subir une sync implicite")
ok("le début rendu n'est pas exactement A" in renderer_source, "Assertion endpoint A bridge absente")
ok("la fin rendue n'est pas exactement B" in renderer_source, "Assertion endpoint B bridge absente")
ok("fps={fps}" not in transition_render_source.split('if compositing_mode == "v2_package":',1)[1].split('if compositing_mode == "optical_bridge":',1)[0], "Le bridge V2 est encore resamplé dans le graphe final")
ok("PRESENTATION_WATCHDOG_RETRY_MS = 20" in playback_source, "Watchdog paint-ack V32.7 absent")
timeline_view_source = (ROOT / "src/cutdeck/ui/timeline_view.py").read_text(encoding="utf-8")
main_window_source = (ROOT / "src/cutdeck/ui/main_window.py").read_text(encoding="utf-8")
ok("PREBUFFER_FRAMES = 2" in live_worker_source, "Amorçage vidéo rapide V32.7 absent")
ok("PREBUFFER_MS = 100" in playback_source, "Amorçage audio rapide V32.7 absent")
ok("self._scene_rebuilding = True" in timeline_view_source, "Garde reconstruction Qt absente")
ok("tuple(scene.items())" in timeline_view_source, "Transaction de sélection Qt absente")
transition_handler = main_window_source.split("def _transition_selected", 1)[1].split("def _edit_point_selected", 1)[0]
ok("select_clip_ids" not in transition_handler, "Désélection Qt réentrante réintroduite")
ok("self._presentation_timer.setSingleShot(True)" in playback_source, "Timer de présentation 250 Hz encore actif")
ok("SequentialFramePacer" in playback_source, "Cadenceur séquentiel absent")
ok("frame = self._frames.popleft()" in playback_source, "FIFO de frames absente")
ok("self.skipped_total +=" not in playback_source, "Le présentateur peut encore jeter volontairement des frames")
ok("session.audio_sink.processedUSecs()" not in playback_source, "QAudioSink pilote encore la sélection vidéo")
ok("frameReady = Signal(object, int, int, object)" in playback_source, "Signal frame sans jeton paint-ack")
ok("inflight_token" in playback_source and "record_frame_painted" in playback_source, "Paint-ack strict absent")
ok("frame_token: object = None" in video_monitor_source, "Jeton de peinture absent du moniteur")
ok("self.video_canvas.set_frame(data, width, height, frame_token)" in video_monitor_source, "VideoMonitor perd le jeton paint-ack")
ok("class TransitionFamilyCard" in ui_library_source, "Cartes de familles absentes")
ok("columns = 3 if self.expanded else 1" in ui_library_source, "Bibliothèque compacte par famille absente")
ok("class TransitionWorkspaceDialog(QDialog)" in ui_inspector_source, "Fenêtre Transitions complète absente")
ok("self.resize(1220, 820)" in ui_inspector_source, "Dimension de l'espace Transitions inattendue")
compositor_source = (ROOT / "src/cutdeck/engines/transition_runtime/compositor.py").read_text(encoding="utf-8")
ok("self._gpu_lock = threading.RLock()" in compositor_source, "Verrou GPU absent")
ok("while len(pool) <= index" in compositor_source, "Croissance sûre du pool natif absente")
tests["v325_architecture"] = {
    "live_path": "lossless_transition_bridges",
    "python_frame_swap_during_play": False,
    "bridge_schema": 10,
    "play_start": "cached_only_nonblocking",
    "deterministic_cfr": "down+round+post-trim",
    "vsync_passthrough": True,
    "paint_ack": True,
    "presentation_timer": "adaptive_single_shot",
    "intentional_frame_drop": False,
    "family_cards": 18,
    "full_transition_workspace": True,
}
tests["lossless_bridge_live_pipeline"] = True

# 9) Preview/export code path parity for the transition runtime.
if native is not None:
    rt2 = TransitionRuntime(native, None)  # type: ignore[arg-type]
else:
    assert fallback is not None
    rt2 = TransitionRuntime(fallback, None)  # type: ignore[arg-type]
exp = ExportEngine.__new__(ExportEngine)
exp.transition_runtime = rt2
pkg = next(p for p in packages if p.id == "smooth_push")
prg = pkg.compile(w,h,random_seed=123)
assets = pkg.load_assets()
for idx in (1, 3, 5):
    direct = rt2.render_frame(prg, frame_a, frame_b, frame_index=idx, frame_count=7, assets=assets, use_cache=False)
    exported = ExportEngine.render_transition_frame(exp, prg, frame_a, frame_b, frame_index=idx, frame_count=7, assets=assets)
    ok(direct == exported, f"Preview/export divergent à l'index {idx}")
tests["preview_export_frame_parity"] = True

# 10) Windows DLL/static backend checks. Runtime hardware matrix is only
# certified when actually executed on Windows hardware.
main_dll = ROOT / "resources" / "native" / "cutdeck_transition_compositor.dll"
helper_dll = ROOT / "resources" / "native" / "cutdeck_transition_compositor_v2.dll"
ok(main_dll.is_file(), "DLL ABI8 absente")
ok(helper_dll.is_file(), "DLL D3D11 helper absente")
tests["windows_binaries"] = {
    "abi8_sha256": sha256(main_dll), "d3d11_helper_sha256": sha256(helper_dll),
    "cpu_force_switch": "CUTDECK_TRANSITION_GPU=cpu",
}
if os.name == "nt":
    default_comp = NativeLibraryCompositor(main_dll)
    tests["windows_default_backend"] = default_comp.capabilities.backend
    old = os.environ.get("CUTDECK_TRANSITION_GPU")
    os.environ["CUTDECK_TRANSITION_GPU"] = "cpu"
    try:
        cpu_comp = NativeLibraryCompositor(main_dll)
        ok("cpu" in cpu_comp.capabilities.backend, f"Forçage CPU inefficace: {cpu_comp.capabilities.backend}")
        tests["windows_cpu_backend"] = cpu_comp.capabilities.backend
    finally:
        if old is None: os.environ.pop("CUTDECK_TRANSITION_GPU", None)
        else: os.environ["CUTDECK_TRANSITION_GPU"] = old
    report["manual_windows_matrix"] = [
        "WARP doit être observé sur une configuration où la création D3D11 matérielle échoue/désactivée.",
        "Répéter la recette sur Intel, AMD et NVIDIA si disponibles.",
    ]
else:
    report["manual_windows_matrix"] = [
        "D3D11 matériel non exécutable sur cet hôte non-Windows.",
        "WARP non exécutable sur cet hôte non-Windows.",
        "Répéter VALIDATION_V32_WINDOWS.cmd sur plusieurs PC Windows (Intel/AMD/NVIDIA si disponibles).",
    ]

# 11) Real FFmpeg mixed-codec/mixed-resolution export.
tools = FFmpegTools.locate()
if not ARGS.skip_export and tools.available:
    with tempfile.TemporaryDirectory(prefix="cutdeck-v32-export-") as td:
        d = Path(td)
        a_path, b_path, out_path = d / "a_h264.mp4", d / "b_h265.mp4", d / "out.mp4"
        run([tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=3", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(a_path)])
        run([tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=3,hue=h=95", "-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "log-level=error", "-pix_fmt", "yuv420p", str(b_path)])
        project = make_model_project((a_path, b_path))
        TimelineEngine(project.timeline).add_transition(project, "smooth_push", "c1", "c2", 400_000, alignment="center")
        pm = ProjectManager(); saved = pm.save(project, d / "qa.cutdeck.json"); project = pm.load(saved)
        settings = ExportSettings(
            key="qa", label="QA", description="", width=640, height=360,
            fps_numerator=25, fps_denominator=1, audio_sample_rate=48_000,
            preset="ultrafast", crf=28,
        )
        engine = ExportEngine(tools)
        result = engine.export(project, out_path, settings=settings)
        ok(result.duration_us == 4_000_000, f"Durée export inattendue: {result.duration_us}")
        probe = json.loads(run([tools.ffprobe, "-v", "error", "-show_entries", "stream=codec_name,width,height,r_frame_rate", "-show_entries", "format=duration", "-of", "json", str(out_path)]).stdout)
        video = next(s for s in probe["streams"] if s.get("width"))
        ok(video.get("codec_name") == "h264", f"Codec export inattendu: {video}")
        ok((video.get("width"), video.get("height")) == (640,360), f"Résolution export incorrecte: {video}")
        ok(video.get("r_frame_rate") == "25/1", f"FPS export incorrect: {video}")
        # Decode a window around the cut and reject frozen, fully-black or empty-border frames.
        raw = subprocess.run([
            tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-ss", "1.6", "-i", str(out_path),
            "-t", "0.8", "-an", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"
        ], check=True, stdout=subprocess.PIPE).stdout
        frame_bytes = 640*360*3
        frames = [raw[i:i+frame_bytes] for i in range(0, len(raw)-frame_bytes+1, frame_bytes)]
        ok(len(frames) >= 15, f"Trop peu de frames décodées: {len(frames)}")
        hashes = [hashlib.sha256(f).digest() for f in frames]
        ok(all(a != b for a,b in zip(hashes, hashes[1:])), "Frame export répétée autour de la coupe")
        for i, f in enumerate(frames):
            arr = np.frombuffer(f, dtype=np.uint8).reshape(360,640,3)
            ok(int(arr.max()) > 0, f"Écran noir export frame {i}")
            borders = np.concatenate((arr[0].reshape(-1,3), arr[-1].reshape(-1,3), arr[:,0].reshape(-1,3), arr[:,-1].reshape(-1,3)))
            ok(float(borders.mean()) > 1.0, f"Bordure vide/noire export frame {i}")
        tests["mixed_codec_export"] = {
            "inputs": ["H.264 320x180 25fps", "H.265 640x360 30fps"],
            "output": "H.264 640x360 25fps", "duration_s": 4.0,
            "frames_checked_around_cut": len(frames),
        }
else:
    tests["mixed_codec_export"] = "skipped"

# 12) Source-tree compilation.
import compileall
ok(compileall.compile_dir(str(ROOT / "src"), quiet=1, force=True), "Compilation Python src/ échouée")
tests["python_compile"] = True

report["status"] = "PASS_AUTOMATED"
text = json.dumps(report, ensure_ascii=False, indent=2)
print(text)
if ARGS.report:
    ARGS.report.parent.mkdir(parents=True, exist_ok=True)
    ARGS.report.write_text(text + "\n", encoding="utf-8")
