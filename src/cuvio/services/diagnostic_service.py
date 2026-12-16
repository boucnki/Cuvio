from __future__ import annotations

import json
import os
import platform
import sys
import threading
import time
import uuid
import zipfile
from collections import Counter, deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cuvio.core.models import Project


AI_EVENT_PREFIXES = (
    "silence_", "scene_", "autozoom_", "face_", "voice_", "audio_enhancement_",
    "transcription_", "subtitle_",
    "color_", "automatic_color_",
)


class DiagnosticService:
    """Thread-safe JSON-lines journal and one-file support bundle."""

    MAX_BYTES = 10 * 1024 * 1024
    MAX_RECENT_EVENTS = 2_000

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._started = time.monotonic()
        self._session_id = uuid.uuid4().hex
        self._sequence = 0
        self._recent_events: deque[dict[str, Any]] = deque(maxlen=self.MAX_RECENT_EVENTS)
        # Last known project state: each edit is journalled as a compact diff
        # (« what changed ») instead of a complete copy of the project.
        self._last_state: dict[str, Any] | None = None
        self._last_project_id: str | None = None
        self._edits_since_full = 0
        # V0.9.3 : mesures de lecture (fluidité, 1re image, sauts, mémoire).
        self._playback: deque[dict[str, Any]] = deque(maxlen=400)
        self._handle = None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._rotate_if_needed()

    def write(self, event: str, *, level: str = "INFO", **data: Any) -> None:
        with self._lock:
            self._sequence += 1
            payload = {
                "time_utc": datetime.now(UTC).isoformat(timespec="milliseconds"),
                "session_id": self._session_id,
                "sequence": self._sequence,
                "elapsed_ms": round((time.monotonic() - self._started) * 1_000),
                "thread": threading.current_thread().name,
                "level": str(level).upper(),
                "event": str(event),
                "data": _json_safe(data),
            }
            self._recent_events.append(payload)
            if event in _PLAYBACK_EVENTS:
                self._playback.append({
                    "event": str(event),
                    "time": payload["time_utc"],
                    "rss_mb": process_memory_mb(),
                    **payload["data"],
                })
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            try:
                # Rotate during long editing sessions too, not only at launch.
                if self._sequence % 64 == 0:
                    self._rotate_if_needed()
                # V0.18.5 : fichier gardé ouvert. L'ouvrir à chaque ligne coûtait
                # jusqu'à 500 ms chez Clément (antivirus) et gelait l'interface.
                handle = self._handle
                if handle is None or handle.closed:
                    handle = self._handle = self.path.open("a", encoding="utf-8")
                handle.write(encoded + "\n")
                handle.flush()
            except OSError:
                self._close_handle()

    def session_start(self, version: str) -> None:
        self.write(
            "session_start",
            version=version,
            python=sys.version,
            python_bits=64 if sys.maxsize > 2**32 else 32,
            executable=sys.executable,
            platform=platform.platform(),
            windows_version=platform.win32_ver(),
            machine=platform.machine(),
            processor=platform.processor(),
            cpu_count=os.cpu_count(),
            working_directory=str(Path.cwd()),
            arguments=sys.argv,
        )

    FULL_SNAPSHOT_REASONS = frozenset({
        "manual_diagnostic_request", "controller_initialized", "project_attached",
        "project_saved", "application_close",
    })
    FULL_SNAPSHOT_EVERY = 40

    def _project_state(self, project: Project) -> dict[str, Any]:
        media = []
        for asset in project.media.values():
            source = Path(asset.source_path)
            try:
                source_size = source.stat().st_size
            except OSError:
                source_size = None
            media.append({
                "id": asset.id, "filename": asset.filename,
                "source_path": asset.source_path, "online": asset.is_online,
                "source_size_bytes": source_size, "duration_us": asset.duration_us,
                "resolution": [asset.width, asset.height],
                "fps": [asset.fps_numerator, asset.fps_denominator],
                "fps_decimal": asset.fps, "video_codec": asset.video_codec,
                "audio_codec": asset.audio_codec, "has_video": asset.has_video,
                "media_kind": asset.media_kind,
                "has_audio": asset.has_audio,
            })
        return {
            "project_id": project.id,
            "project_name": project.name,
            "settings": project.settings.to_dict(),
            "sequence_fps": (
                project.settings.fps_numerator / max(1, project.settings.fps_denominator)
            ),
            "duration_us": project.timeline.duration_us,
            "media": media,
            "clips": [clip.to_dict() for clip in project.timeline.sorted_clips()],
            "titles": [title.to_dict() for title in project.timeline.sorted_title_clips()],
            "transitions": [
                transition.to_dict()
                for transition in getattr(project.timeline, "transitions", [])
                if hasattr(transition, "to_dict")
            ],
            "track_states": {
                str(track): project.timeline.track_state(track).to_dict()
                for track in project.timeline.active_track_ids
            },
            "subtitles": [cue.to_dict() for cue in project.subtitles],
            "subtitle_timeline_signature": project.subtitle_timeline_signature,
            "subtitle_track": project.subtitle_track.to_dict(),
        }

    # V0.9.3 : sur un long montage, photographier le projet coûtait ~50 ms à
    # CHAQUE modification.  Les modifications rapprochées (moins d'une seconde)
    # sont regroupées dans la photo suivante : rien n'est perdu, le « avant →
    # après » couvre simplement plusieurs actions.
    EDIT_SNAPSHOT_INTERVAL_S = 1.0

    def project_snapshot(self, project: Project, reason: str) -> None:
        previous = self._last_state
        full = (
            previous is None
            or reason in self.FULL_SNAPSHOT_REASONS
            or self._last_project_id != project.id
            or self._edits_since_full >= self.FULL_SNAPSHOT_EVERY
        )
        now = time.monotonic()
        pending = getattr(self, "_pending_actions", [])
        if not full and now - getattr(self, "_last_snapshot_time", 0.0) < self.EDIT_SNAPSHOT_INTERVAL_S:
            pending.append(str(reason))
            self._pending_actions = pending[-50:]
            return
        if pending:
            reason = " + ".join([*pending, str(reason)])
            self._pending_actions = []
        # Seules deux modifications consécutives sont regroupées : la première
        # après une photo complète est toujours journalisée.
        self._last_snapshot_time = 0.0 if full else now
        state = _json_safe(self._project_state(project))
        if full:
            self._edits_since_full = 0
            self.write(
                "project_snapshot", reason=reason, **state,
                title_count=len(state["titles"]),
                subtitle_count=len(state["subtitles"]),
            )
        else:
            self._edits_since_full += 1
            changes: list[dict[str, Any]] = []
            _diff_state(previous, state, "", changes)
            self.write(
                "project_edit",
                action=reason,
                change_count=len(changes),
                changes=changes[:80],
                truncated=max(0, len(changes) - 80),
            )
        self._last_state = state
        self._last_project_id = project.id

    def create_bundle(self, project: Project, project_path: Path | None = None) -> Path:
        """Create the single ZIP the user can send for a complete diagnosis."""
        self.project_snapshot(project, "manual_diagnostic_request")
        summary = self._readable_summary(project, project_path)
        bundle = self.path.with_name("cuvio-diagnostic-complet.zip")
        temporary = bundle.with_suffix(".zip.tmp")
        files = [self.path]
        previous = self.path.with_name(self.path.stem + "-precedent" + self.path.suffix)
        if previous.is_file():
            files.append(previous)
        candidates = [
            self.path.parent / "cuvio-crash.log",
            self.path.parent / "cuvio-install.log",
            Path.cwd() / "cuvio-install.log",
            Path(sys.executable).resolve().parent.parent.parent / "cuvio-install.log",
        ]
        for candidate in candidates:
            if candidate.is_file() and candidate.resolve() not in {
                item.resolve() for item in files
            }:
                files.append(candidate)
        try:
            with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
                archive.writestr("LISEZ-MOI-DIAGNOSTIC.txt", summary)
                archive.writestr("MESURES-LECTURE.txt", self.playback_report(project))
                for source in files:
                    archive.write(source, arcname=source.name)
            os.replace(temporary, bundle)
            self.write(
                "manual_diagnostic_bundle_ready", bundle=str(bundle),
                included_files=[item.name for item in files],
                bundle_size_bytes=bundle.stat().st_size,
            )
        except OSError as exc:
            temporary.unlink(missing_ok=True)
            self.write("manual_diagnostic_bundle_failed", level="ERROR", error=repr(exc))
            raise
        return bundle

    def playback_report(self, project: Project | None = None) -> str:
        """Mesures de fluidité de la lecture (V0.9.3), lisibles."""

        with self._lock:
            items = list(self._playback)
        sessions = [item for item in items if item["event"] == "playback_session_summary"]
        seeks = [item for item in items if item["event"] == "seek_frame_ready"]
        lines = [
            "CUVIO — MESURES DE LECTURE", "=" * 72,
            "Une ligne par lecture (de Lecture à Pause/saut) et par saut.",
            "« perdues » = images décodées mais jamais affichées (retard) ;",
            "« trous » = moments où l'image n'a pas changé à temps.",
            "",
        ]
        if project is not None:
            lines.append(
                f"Montage : {project.timeline.duration_us / 1_000_000:.1f} s — "
                f"{len(project.timeline.clips)} clip(s) — {len(project.media)} média(s)"
            )
        lines.append(f"Mémoire actuelle de Cuvio : {process_memory_mb() or '?'} Mo")
        played = [item for item in sessions if int(item.get("presented") or 0) > 0]
        if played:
            firsts = sorted(float(item.get("first_frame_ms") or 0) for item in played)
            rates = []
            lost_total = shown_total = 0
            for item in played:
                elapsed = max(0.001, (float(item.get("elapsed_ms") or 0) - float(item.get("first_frame_ms") or 0)) / 1000)
                rates.append(int(item.get("presented") or 0) / elapsed)
                lost_total += int(item.get("skipped") or 0) + int(item.get("stale_dropped") or 0)
                shown_total += int(item.get("presented") or 0)
            lines += [
                "",
                f"Lectures : {len(played)} — 1re image médiane {firsts[len(firsts) // 2]:.0f} ms, "
                f"pire {firsts[-1]:.0f} ms",
                f"Images affichées : {shown_total} — perdues : {lost_total} "
                f"({100 * lost_total / max(1, shown_total + lost_total):.1f} %)",
                f"Cadence affichée : médiane {sorted(rates)[len(rates) // 2]:.1f} i/s, "
                f"plus basse {min(rates):.1f} i/s",
            ]
        if seeks:
            delays = sorted(float(item.get("latency_ms") or 0) for item in seeks)
            lines.append(
                f"Sauts : {len(seeks)} — image affichée en {delays[len(delays) // 2]:.0f} ms "
                f"(médiane), pire {delays[-1]:.0f} ms"
            )
        rss = [int(item["rss_mb"]) for item in items if item.get("rss_mb")]
        if rss:
            lines.append(f"Mémoire pendant la lecture : {min(rss)} → {max(rss)} Mo")
        lines += ["", "DÉTAIL (les plus récentes en dernier)", "-" * 72]
        for item in items[-120:]:
            if item["event"] == "seek_frame_ready":
                lines.append(
                    f"{item['time'][11:19]} saut vers {int(item.get('position_us') or 0) / 1e6:9.2f} s : "
                    f"image en {float(item.get('latency_ms') or 0):6.0f} ms | mémoire {item.get('rss_mb') or '?'} Mo"
                )
                continue
            elapsed = max(0.001, (float(item.get("elapsed_ms") or 0) - float(item.get("first_frame_ms") or 0)) / 1000)
            shown = int(item.get("presented") or 0)
            lines.append(
                f"{item['time'][11:19]} lecture {float(item.get('elapsed_ms') or 0) / 1000:6.1f} s : "
                f"1re image {float(item.get('first_frame_ms') or 0):6.0f} ms | "
                f"{shown / elapsed if shown else 0:5.1f} i/s | affichées {shown} | "
                f"perdues {int(item.get('skipped') or 0) + int(item.get('stale_dropped') or 0)} | "
                f"trous {int(item.get('presentation_gaps') or 0)} "
                f"(max {int(item.get('max_presentation_gap_us') or 0) / 1000:.0f} ms) | "
                f"famine {int(item.get('buffer_starve_events') or 0)} | "
                f"mémoire {item.get('rss_mb') or '?'} Mo"
            )
        if not items:
            lines.append("Aucune lecture mesurée pendant cette session.")
        return "\n".join(lines) + "\n"

    def _readable_summary(self, project: Project, project_path: Path | None) -> str:
        events = list(self._recent_events)
        event_counts = Counter(str(item.get("event", "")) for item in events)
        ai_events = [item for item in events if str(item.get("event", "")).startswith(AI_EVENT_PREFIXES)]
        alerts = [item for item in events if str(item.get("level", "INFO")).upper() in {"WARNING", "ERROR", "CRITICAL"}]
        session = next(
            (item.get("data", {}) for item in events if item.get("event") == "session_start"),
            {},
        )
        lines = [
            "CUVIO — DIAGNOSTIC LISIBLE", "=" * 72,
            "Lecture conseillée : ENVIRONNEMENT → ACTIONS RÉCENTES (ce que",
            "l’utilisateur a modifié, avant → après) → ERREURS → TITRES/CLIPS.",
            "",
            f"Généré : {datetime.now(UTC).isoformat(timespec='seconds')}",
            f"Version Cuvio : {session.get('version', '?')}",
            f"Système : {session.get('platform', platform.platform())} — "
            f"{session.get('cpu_count', os.cpu_count())} cœurs",
            f"Python : {str(session.get('python', sys.version)).split()[0]}",
            *_environment_lines(),
            f"Session : {self._session_id}",
            f"Durée de session : {(time.monotonic() - self._started):.1f} s",
            f"Projet : {project.name} ({project.id})",
            f"Fichier projet : {project_path or 'non enregistré'}",
            "Séquence : "
            f"{project.settings.width}x{project.settings.height} — "
            f"{project.settings.fps_numerator / max(1, project.settings.fps_denominator):.3f} i/s — "
            f"audio {project.settings.audio_sample_rate} Hz",
            f"Timeline : {project.timeline.duration_us / 1_000_000:.3f} s — "
            f"{len(project.timeline.clips)} clip(s) — "
            f"{len(project.timeline.title_clips)} titre(s) — {len(project.media)} média(s)",
            f"Sous-titres : {len(project.subtitles)} — "
            f"signature audio : {project.subtitle_timeline_signature or 'absente'}",
            "", "CLIPS", "-" * 72,
        ]
        for clip in project.timeline.sorted_clips():
            media = project.media.get(clip.media_id)
            keyframes = getattr(clip, "property_keyframes", {})
            keyframe_summary = ",".join(
                f"{name}:{len(values)}"
                for name, values in sorted(keyframes.items())
            ) or "aucune"
            lines.append(
                f"• {clip.id} | piste {clip.track} | timeline "
                f"{clip.timeline_start_us / 1_000_000:.3f}s → "
                f"{(clip.timeline_start_us + clip.duration_us) / 1_000_000:.3f}s | source "
                f"{clip.source_in_us / 1_000_000:.3f}s → {clip.source_out_us / 1_000_000:.3f}s | "
                f"{media.filename if media else 'média manquant'} | "
                f"keyframes={keyframe_summary} | "
                "couleur="
                f"{'active' if getattr(clip, 'color_correction_enabled', True) else 'masquée'} "
                f"LUT={getattr(clip, 'lut_name', '') or 'aucune'} "
                f"LUT_active={bool(getattr(clip, 'lut_enabled', True))} "
                f"LUT_intensité={getattr(clip, 'lut_intensity_percent', 100.0):.1f}% "
                f"LUT_disponible={bool(getattr(clip, 'lut_path', '')) and Path(getattr(clip, 'lut_path', '')).is_file()} "
                f"LUT_fichier={getattr(clip, 'lut_path', '') or 'aucun'} "
                f"expo={getattr(clip, 'exposure_ev', 0.0):.2f}EV "
                f"contraste={getattr(clip, 'contrast_percent', 0.0):.1f}% "
                f"tons_clairs={getattr(clip, 'highlights_percent', 0.0):.1f}% "
                f"tons_foncés={getattr(clip, 'shadows_percent', 0.0):.1f}% "
                f"blancs={getattr(clip, 'whites_percent', 0.0):.1f}% "
                f"noirs={getattr(clip, 'blacks_percent', 0.0):.1f}% "
                f"saturation={getattr(clip, 'saturation_percent', 100.0):.1f}% "
                f"vibrance={getattr(clip, 'vibrance_percent', 0.0):.1f}% "
                f"température={getattr(clip, 'temperature_percent', 0.0):.1f} "
                f"teinte={getattr(clip, 'tint_percent', 0.0):.1f} "
                f"décoloration={getattr(clip, 'fade_percent', 0.0):.1f}% | "
                f"audio_amélioré={bool(getattr(clip, 'voice_enhancement_enabled', False))}"
            )
        lines.extend(["", "TITRES", "-" * 72])
        if not project.timeline.title_clips:
            lines.append("Aucun titre enregistré dans le projet.")
        for index, title in enumerate(project.timeline.sorted_title_clips(), start=1):
            lines.extend(_title_lines(index, title))
        lines.extend(["", "SOUS-TITRES", "-" * 72])
        track = project.subtitle_track
        lines.append(
            f"Piste : incrusté={track.burn_in} visible={track.visible} "
            f"verrouillé={track.locked} style={track.style_id} "
            f"position_y={track.position_y_percent:.0f}% lignes_max={track.max_lines} "
            f"mode={track.word_timing_mode} effet_mot={getattr(track, 'word_effect', 'none')} mots_max={getattr(track, 'max_words', 0)} entrée={getattr(track, 'entry_animation', 'none')} sortie={getattr(track, 'exit_animation', 'none')} vitesse={getattr(track, 'animation_speed_percent', 100)}% police={track.style.font_family!r} "
            f"{track.style.font_size_px:.0f}px(réf. 1080)"
        )
        try:
            from cuvio.engines.subtitle_render import layout_parameters

            layout = layout_parameters(track)
            lines.append(
                "Mise en page mot à mot : "
                + ("ACTIVE" if layout["active"] else "inactive")
                + f" mot_clé={layout['keyword_scale'] * 100:.0f}%"
                + f" graisse={layout['keyword_weight'] or 'style'}"
                + f" italique={layout['keyword_italic']} autres={layout['other_scale'] * 100:.0f}%"
                + f" fantôme={bool(layout.get('keyword_ghost'))} grossit={layout['keyword_grow_ms']}ms fondu={layout['word_fade_ms']}ms balayage={layout['keyword_sweep_ms']}ms"
                + f" mots_clés_auto={layout['keyword_count']} majuscules_mots={layout['title_case']}"
            )
            # V0.4.9.6: new style options + images per caption (lag check).
            from cuvio.engines.subtitle_render import subtitle_word_states

            images = [
                len(subtitle_word_states(project, cue) or [None])
                for cue in project.subtitles[:200]
            ]
            lines.append(
                "Styles V0.4.9.6 : "
                + f"pop={layout['word_pop_ms']}ms inclinaison={layout['word_tilt']}°"
                + f" palette={len(layout['word_palette'])} forme={layout['word_shape'] or 'aucune'}"
                + f" pile={layout['stack']} néon={layout['neon_flicker']}"
                + f" dégradé={layout['gradient_sweep']} couleur_clé={layout['keyword_color'] or 'texte'}"
                + f" images_par_sous_titre=max {max(images, default=0)}"
                + f" / moy {sum(images) / max(1, len(images)):.1f}"
            )
        except Exception:  # noqa: BLE001 - the report must never fail
            pass
        with_words = sum(1 for cue in project.subtitles if cue.words)
        lines.append(
            f"Timings par mot : {with_words}/{len(project.subtitles)} sous-titre(s), "
            f"{sum(len(cue.words) for cue in project.subtitles)} mot(s)"
        )
        own = [cue for cue in project.subtitles if getattr(cue, "look", None)]
        if own:
            styles = sorted({str(cue.look.get("style_id", "piste")) for cue in own})
            lines.append(
                f"Sous-titres avec un style ou une position propre : {len(own)} "
                f"({', '.join(styles)})"
            )
        timeline_end = int(project.timeline.duration_us)
        outside = sum(1 for cue in project.subtitles if cue.start_us >= timeline_end)
        if outside:
            lines.append(
                f"ATTENTION : {outside} sous-titre(s) après la fin du montage "
                f"({timeline_end / 1_000_000:.3f}s)"
            )
        if not project.subtitles:
            lines.append("Aucun sous-titre enregistré dans le projet.")
        for index, cue in enumerate(project.subtitles, start=1):
            # Displayed words (« Est-ce que » = 2), not Whisper tokens.
            shown = len(cue.text.replace("*", "").split())
            timed = "minutés" if cue.words_match_text() else "minutage perdu" if cue.words else ""
            lines.append(
                f"{index}. {cue.start_us / 1_000_000:.3f}s → "
                f"{cue.end_us / 1_000_000:.3f}s | {cue.text!r} | {shown} mot(s)"
                + (f" {timed}" if timed else "")
                + (" | HORS TIMELINE" if cue.start_us >= timeline_end else "")
            )
        lines.extend(["", "ACTIONS RÉCENTES (avant → après)", "-" * 72])
        actions = [
            item for item in events
            if item.get("event") in {"project_edit", "undo", "redo", "title_restored"}
            or (
                item.get("event") == "project_snapshot"
                and item.get("data", {}).get("reason") not in self.FULL_SNAPSHOT_REASONS
            )
        ]
        if not actions:
            lines.append("Aucune modification pendant cette session.")
        for item in actions[-80:]:
            lines.extend(_readable_action(item))
        lines.extend(["", "ÉVÉNEMENTS (COMPTEURS)", "-" * 72])
        for name, count in sorted(event_counts.items()):
            lines.append(f"{name}: {count}")
        lines.extend(["", "OUTILS IA — CHRONOLOGIE RÉCENTE", "-" * 72])
        if not ai_events:
            lines.append("Aucun outil IA utilisé pendant cette session.")
        lines.extend(_readable_event(item) for item in ai_events[-250:])
        lines.extend(["", "AVERTISSEMENTS ET ERREURS", "-" * 72])
        if not alerts:
            lines.append("Aucun avertissement ni erreur enregistré.")
        lines.extend(_readable_event(item) for item in alerts[-100:])
        lines.extend(["", "ERREURS DES SESSIONS PRÉCÉDENTES (résumé du journal)", "-" * 72])
        lines.extend(self._historical_alerts())
        lines.extend(["", "FLUIDITÉ — LECTURES RÉCENTES", "-" * 72])
        summaries = [
            item.get("data", {})
            for item in events
            if item.get("event") == "playback_session_summary"
        ]
        if not summaries:
            lines.append("Aucune lecture terminée mesurée dans cette session.")
        for summary in summaries[-20:]:
            lines.append(
                f"Lecture {summary.get('generation')} | "
                f"première image={_number(summary.get('first_frame_ms'))} ms | "
                f"résolution={summary.get('resolution')} | "
                f"décodées={summary.get('decoded')} | "
                f"présentées={summary.get('presented')} | "
                f"peintes={summary.get('painted')} | "
                f"sautées={summary.get('skipped')} | "
                f"tampon audio={summary.get('audio_buffer_bytes')} octets"
                + _regularity_text(summary)
            )
        lines.extend(_seek_summary_lines(events))
        # V0.4.9.8: caption images not ready in time during playback.
        captions = [
            item.get("data", {})
            for item in events
            if item.get("event") == "subtitle_playback_summary"
        ]
        for summary in captions[-20:]:
            lines.append(
                f"Sous-titres en lecture | images={summary.get('caption_images')} | "
                f"pas prêtes à temps={summary.get('not_ready')} | "
                f"réduction aperçu={summary.get('preview_scale')}"
            )
        lines.extend([
            "", "CONTENU DU PAQUET", "-" * 72,
            "Le fichier .log contient la chronologie JSONL détaillée, ordonnée par",
            "sequence, avec le thread et le temps écoulé. Aucun média, image, audio,",
            "mot de passe, jeton ou variable d’environnement n’est copié dans ce ZIP.",
            "Les chemins locaux sont conservés car ils sont utiles au diagnostic.", "",
        ])
        return "\n".join(lines)

    def _historical_alerts(self) -> list[str]:
        """Warnings/errors of every session still in the journal files."""

        grouped: dict[str, dict[str, Any]] = {}
        versions: dict[str, str] = {}
        previous = self.path.with_name(self.path.stem + "-precedent" + self.path.suffix)
        for source in (previous, self.path):
            try:
                handle = source.open("r", encoding="utf-8", errors="replace")
            except OSError:
                continue
            with handle:
                for line in handle:
                    if '"event":"session_start"' in line:
                        try:
                            start = json.loads(line)
                            versions[start.get("session_id")] = str(
                                start.get("data", {}).get("version", "?")
                            )
                        except ValueError:
                            pass
                        continue
                    if '"level":"WARNING"' not in line and '"level":"ERROR"' not in line \
                            and '"level":"CRITICAL"' not in line:
                        continue
                    try:
                        item = json.loads(line)
                    except ValueError:
                        continue
                    if item.get("session_id") == self._session_id:
                        continue
                    name = str(item.get("event", "?"))
                    entry = grouped.setdefault(
                        name, {"count": 0, "sessions": set(), "versions": set()}
                    )
                    entry["count"] += 1
                    entry["sessions"].add(item.get("session_id"))
                    entry["versions"].add(versions.get(item.get("session_id"), "?"))
                    entry["last_time"] = item.get("time_utc", "?")
                    entry["last_data"] = json.dumps(
                        item.get("data", {}), ensure_ascii=False, sort_keys=True
                    )[:400]
        if not grouped:
            return ["Aucune erreur dans les sessions précédentes."]
        lines = []
        for name, entry in sorted(grouped.items(), key=lambda pair: -pair[1]["count"]):
            lines.append(
                f"• {name} × {entry['count']} ({len(entry['sessions'])} session(s)) — "
                f"dernière : {entry['last_time']} — versions : "
                f"{', '.join(sorted(entry['versions']))}"
            )
            lines.append(f"    {entry['last_data']}")
        return lines

    def _close_handle(self) -> None:
        handle, self._handle = getattr(self, "_handle", None), None
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass

    def _rotate_if_needed(self) -> None:
        try:
            if not self.path.is_file():
                self._close_handle()          # fichier retiré : on le recrée
                return
            if self.path.stat().st_size < self.MAX_BYTES:
                return
            self._close_handle()
            previous = self.path.with_name(self.path.stem + "-precedent" + self.path.suffix)
            previous.unlink(missing_ok=True)
            self.path.replace(previous)
        except OSError:
            pass


_SERVICE: DiagnosticService | None = None


def default_diagnostic_path() -> Path:
    local_data = os.environ.get("LOCALAPPDATA")
    root = Path(local_data) if local_data else Path.home() / ".cuvio"
    return root / "Cuvio" / "logs" / "cuvio-diagnostic-complet.log"


def initialize_diagnostics(version: str) -> DiagnosticService | None:
    global _SERVICE
    try:
        _SERVICE = DiagnosticService(default_diagnostic_path())
        _SERVICE.session_start(version)
    except OSError:
        _SERVICE = None
    return _SERVICE


def diagnostic_path() -> Path:
    return _SERVICE.path if _SERVICE is not None else default_diagnostic_path()


def diagnostic_bundle(project: Project, project_path: Path | None = None) -> Path:
    if _SERVICE is None:
        raise OSError("Le service de diagnostic n’est pas disponible.")
    return _SERVICE.create_bundle(project, project_path)


def diagnostic_log(event: str, *, level: str = "INFO", **data: Any) -> None:
    if _SERVICE is not None:
        _SERVICE.write(event, level=level, **data)


def diagnostic_project_snapshot(project: Project, reason: str) -> None:
    if _SERVICE is not None:
        _SERVICE.project_snapshot(project, reason)


_PLAYBACK_EVENTS = frozenset({"playback_session_summary", "seek_frame_ready"})


def process_memory_mb() -> int | None:
    """Mémoire vive utilisée par Cuvio (Mo), sans dépendance externe."""

    try:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            class _Counters(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = _Counters()
            counters.cb = ctypes.sizeof(_Counters)
            # Types 64 bits explicites : sans eux, le pseudo-handle -1 était
            # tronqué en 32 bits et la mesure échouait (« ? Mo » en V0.9.3).
            current = ctypes.windll.kernel32.GetCurrentProcess
            current.restype = wintypes.HANDLE
            current.argtypes = []
            query = ctypes.windll.kernel32.K32GetProcessMemoryInfo
            query.restype = wintypes.BOOL
            query.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Counters), wintypes.DWORD]
            if query(current(), ctypes.byref(counters), counters.cb):
                return int(counters.WorkingSetSize // (1024 * 1024))
            return None
        with open("/proc/self/status", encoding="ascii") as handle:
            for line in handle:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) // 1024
    except Exception:  # noqa: BLE001 - une mesure ne doit jamais gêner
        return None
    return None


def _readable_event(item: dict[str, Any]) -> str:
    data = json.dumps(item.get("data", {}), ensure_ascii=False, sort_keys=True)
    return (
        f"[{item.get('time_utc', '?')}] #{item.get('sequence', '?')} "
        f"{item.get('level', 'INFO')} {item.get('event', '?')} — {data}"
    )


def _json_safe(value: Any, *, depth: int = 0) -> Any:
    if depth > 12:
        return "<profondeur maximale atteinte>"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value if len(value) <= 16_384 else value[:16_384] + "…<tronqué>"
    if isinstance(value, bytes):
        return f"<données binaires: {len(value)} octets>"
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        items = list(value.items())
        result = {str(key): _json_safe(item, depth=depth + 1) for key, item in items[:500]}
        if len(items) > 500:
            result["__truncated_items__"] = len(items) - 500
        return result
    if isinstance(value, (list, tuple, set)):
        items = list(value)
        result = [_json_safe(item, depth=depth + 1) for item in items[:500]]
        if len(items) > 500:
            result.append(f"<+{len(items) - 500} élément(s) tronqué(s)>")
        return result
    return _json_safe(repr(value), depth=depth + 1)


# ---------------------------------------------------------------------------
# Readable helpers


def _seek_summary_lines(events: list[dict]) -> list[str]:
    """V0.11.1 : délai d'affichage après un saut de la tête de lecture."""

    seeks = [
        item.get("data", {}) for item in events if item.get("event") == "seek_frame_ready"
    ]
    bursts = [
        item.get("data", {}) for item in events if item.get("event") == "frame_burst_done"
    ]
    if not seeks and not bursts and not any(
        item.get("event") in {"render_segment_ready", "render_cache_playback"} for item in events
    ):
        return []
    lines: list[str] = []
    latencies = sorted(float(item.get("latency_ms") or 0.0) for item in seeks)
    if latencies:
        cached = sum(1 for item in seeks if item.get("cached"))
        median = latencies[len(latencies) // 2]
        p90 = latencies[min(len(latencies) - 1, int(len(latencies) * 0.9))]
        lines.append(
            f"Tête de lecture | sauts={len(latencies)} | image en {median:.0f} ms "
            f"(médiane), {p90:.0f} ms (9 sur 10) | déjà en mémoire={cached}"
        )
    segments = [
        item.get("data", {}) for item in events if item.get("event") == "render_segment_ready"
    ]
    playbacks = [
        item.get("data", {}) for item in events if item.get("event") == "render_cache_playback"
    ]
    if segments:
        mean_ms = sum(float(item.get("elapsed_ms") or 0) for item in segments) / len(segments)
        size_mb = sum(int(item.get("size_kb") or 0) for item in segments) / 1024
        lines.append(
            f"Rendu d'aperçu | morceaux de 2 s rendus={len(segments)} | "
            f"{mean_ms:.0f} ms par morceau | {size_mb:.0f} Mo"
        )
    if playbacks:
        frames = sum(int(item.get("frames") or 0) for item in playbacks)
        lines.append(f"Lecture depuis le rendu | lectures={len(playbacks)} | images={frames}")
    if bursts:
        frames = sum(int(item.get("frames") or 0) for item in bursts)
        lines.append(
            f"Images préparées autour de la tête | rafales={len(bursts)} | images={frames}"
        )
    return lines


def _regularity_text(summary: dict) -> str:
    """V0.11.0 : régularité de la lecture, lisible sans calcul."""

    if "held_frames" not in summary:
        return ""
    try:
        playing_s = (
            float(summary.get("elapsed_ms") or 0.0)
            - float(summary.get("first_frame_ms") or 0.0)
        ) / 1000.0
    except (TypeError, ValueError):
        playing_s = 0.0
    jolts = int(summary.get("presentation_gaps") or 0) + int(summary.get("held_frames") or 0)
    text = f" | à-coups={jolts}"
    if playing_s >= 1.0:
        text += (
            f" ({jolts * 60.0 / playing_s:.0f}/min)"
            f" | images/s≈{int(summary.get('presented') or 0) / playing_s:.1f}"
        )
    if summary.get("cached_frames"):
        text += f" | depuis le rendu={summary.get('cached_frames')}"
    text += (
        f" | retard moyen={_number(summary.get('mean_lateness_ms'))} ms"
        f" | minuterie 1 ms={'oui' if summary.get('timer_1ms') else 'non'}"
    )
    return text


def _number(value: Any) -> Any:
    if isinstance(value, float):
        return round(value, 1)
    return value


def _environment_lines() -> list[str]:
    lines: list[str] = []
    try:
        from cuvio.infrastructure.ffmpeg_tools import FFmpegTools, HIDDEN_PROCESS_FLAGS
        import subprocess

        tools = FFmpegTools.locate()
        version = "?"
        if tools.ffmpeg:
            try:
                output = subprocess.run(
                    [tools.ffmpeg, "-hide_banner", "-version"],
                    capture_output=True, text=True, timeout=5,
                    creationflags=HIDDEN_PROCESS_FLAGS,
                ).stdout
                version = (output.splitlines() or ["?"])[0]
            except (OSError, subprocess.SubprocessError):
                version = "illisible"
        lines.append(f"FFmpeg : {tools.ffmpeg or 'introuvable'} — {version}")
    except Exception as exc:  # noqa: BLE001 - diagnostics must never fail
        lines.append(f"FFmpeg : inconnu ({exc!r})")
    try:
        from cuvio.services.hardware_profile import cached_profile

        profile = cached_profile()
        lines.append(
            "Matériel : " + (profile.summary() if profile is not None else "pas encore mesuré")
        )
        if profile is not None and profile.details:
            lines.append(
                "Essais carte : " + " | ".join(f"{k}={v}" for k, v in profile.details.items())
            )
    except Exception as exc:  # noqa: BLE001
        lines.append(f"Matériel : inconnu ({exc!r})")
    try:
        import onnxruntime  # type: ignore

        lines.append(f"ONNX Runtime (détourage) : {onnxruntime.__version__} — "
                     + ", ".join(onnxruntime.get_available_providers()))
    except Exception as exc:  # noqa: BLE001
        lines.append(f"ONNX Runtime (détourage) : absent ({exc.__class__.__name__})")
    try:
        from cuvio.services.title_texture_cache import shared_title_texture_cache

        lines.append(f"Moteur de titres : {shared_title_texture_cache().renderer.identity}")
    except Exception as exc:  # noqa: BLE001
        lines.append(f"Moteur de titres : inconnu ({exc!r})")
    try:
        from PySide6.QtGui import QGuiApplication

        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            size = screen.size()
            lines.append(
                f"Écran : {size.width()}x{size.height()} — échelle "
                f"{screen.devicePixelRatio():.2f}"
            )
    except Exception:  # noqa: BLE001
        pass
    return lines


def _short(value: Any, limit: int = 160) -> str:
    if isinstance(value, float):
        text = f"{value:.4g}"
    else:
        text = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else repr(value)
    return text if len(text) <= limit else text[:limit] + "…"


def _diff_state(before: Any, after: Any, path: str, out: list[dict[str, Any]]) -> None:
    """Collect « path: before → after » for everything that changed."""

    if len(out) > 400:
        return
    if isinstance(before, dict) and isinstance(after, dict):
        for key in sorted(set(before) | set(after)):
            child = f"{path}.{key}" if path else str(key)
            if key not in before:
                out.append({"path": child, "before": None, "after": _compact(after[key])})
            elif key not in after:
                out.append({"path": child, "before": _compact(before[key]), "after": None})
            else:
                _diff_state(before[key], after[key], child, out)
        return
    if (
        isinstance(before, list) and isinstance(after, list)
        and all(isinstance(item, dict) and "id" in item for item in before + after)
    ):
        old = {item["id"]: item for item in before}
        new = {item["id"]: item for item in after}
        for key in list(old) + [k for k in new if k not in old]:
            child = f"{path}[{str(key)[:8]}]"
            if key not in new:
                out.append({"path": child, "before": "existait", "after": "supprimé"})
            elif key not in old:
                out.append({"path": child, "before": None, "after": "ajouté"})
            else:
                _diff_state(old[key], new[key], child, out)
        return
    if isinstance(before, float) and isinstance(after, (int, float)) or (
        isinstance(after, float) and isinstance(before, (int, float))
    ):
        if abs(float(before) - float(after)) <= 1e-6:
            return
    elif before == after:
        return
    out.append({"path": path, "before": _compact(before), "after": _compact(after)})


def _compact(value: Any) -> Any:
    if isinstance(value, float):
        return round(value, 4)
    if isinstance(value, list) and len(value) <= 4 and all(
        isinstance(item, (int, float)) for item in value
    ):
        return [round(item, 4) if isinstance(item, float) else item for item in value]
    text = json.dumps(value, ensure_ascii=False)
    return value if len(text) <= 300 else text[:300] + "…"


def _readable_action(item: dict[str, Any]) -> list[str]:
    data = item.get("data", {})
    when = str(item.get("time_utc", "?"))[11:19]
    name = item.get("event")
    if name == "project_edit":
        header = f"[{when}] {data.get('action', '?')} — {data.get('change_count', 0)} changement(s)"
        lines = [header]
        for change in data.get("changes", [])[:12]:
            lines.append(
                f"    {change.get('path')}: {_short(change.get('before'))} → "
                f"{_short(change.get('after'))}"
            )
        if data.get("change_count", 0) > 12:
            lines.append(f"    … {data['change_count'] - 12} autre(s)")
        return lines
    if name == "project_snapshot":
        return [f"[{when}] {data.get('reason', '?')} (instantané complet)"]
    details = json.dumps(data, ensure_ascii=False, sort_keys=True)[:200]
    return [f"[{when}] {name} — {details}"]


def _title_lines(index: int, title: Any) -> list[str]:
    from cuvio.core.models import TitleStyle

    lines = [
        f"{index}. {title.id} | piste {title.track} | "
        f"{title.timeline_start_us / 1_000_000:.3f}s → "
        f"{title.timeline_end_us / 1_000_000:.3f}s | {title.text!r}",
        f"    transformation : position=({title.position_x:.1f}, {title.position_y:.1f}) px "
        f"échelle={title.scale_percent:.1f}% (X {title.scale_x_percent:.0f}% / "
        f"Y {title.scale_y_percent:.0f}%) rotation={title.rotation_degrees:.1f}° "
        f"opacité={title.opacity_percent:.0f}% masque G/D={title.crop_left_percent:.0f}/"
        f"{title.crop_right_percent:.0f}% flou_mouvement={title.directional_blur_px:.1f}px "
        f"@{title.directional_blur_angle_degrees:.0f}°",
    ]
    style = title.style.to_dict()
    defaults = TitleStyle().to_dict()
    changed = {
        key: value for key, value in style.items()
        if json.dumps(value) != json.dumps(defaults.get(key))
    }
    lines.append(
        "    style (différent du défaut) : "
        + (", ".join(f"{key}={_short(_compact(value), 60)}" for key, value in sorted(changed.items()))
           or "aucun")
    )
    slots = []
    for category in ("entry", "accent", "exit"):
        slot = title.animation.slot(category)
        if slot is not None:
            slots.append(
                f"{category}={slot.effect_id} {slot.duration_frames} img "
                f"{json.dumps(dict(slot.parameters), ensure_ascii=False)}"
                + ("" if slot.enabled else " (désactivé)")
            )
    lines.append("    effets : " + (" | ".join(slots) or "aucun"))
    if not title.property_keyframes:
        lines.append("    keyframes : aucune")
    for name, values in sorted(title.property_keyframes.items()):
        points = ", ".join(
            f"{item.time_us / 1_000_000:.2f}s={float(item.value):.1f} ({item.interpolation})"
            for item in values[:12]
        )
        lines.append(f"    keyframes {name} : {points}")
    return lines
