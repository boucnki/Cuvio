from __future__ import annotations

import math
import subprocess
import threading
from dataclasses import dataclass

from cuvio.core.exceptions import AnalysisError
from cuvio.core.models import MediaAsset, TimelineClip
from cuvio.infrastructure.ffmpeg_tools import FFmpegTools, spawn_ffmpeg_process
from cuvio.engines.render_plan import hdr_to_sdr_filters


@dataclass(frozen=True, slots=True)
class AutoColorResult:
    exposure_ev: float
    contrast_percent: float
    highlights_percent: float
    shadows_percent: float
    whites_percent: float
    blacks_percent: float
    saturation_percent: float
    vibrance_percent: float
    temperature_percent: float
    tint_percent: float
    fade_percent: float
    frames_analyzed: int

    def values(self) -> dict[str, float]:
        return {
            "exposure_ev": self.exposure_ev,
            "contrast_percent": self.contrast_percent,
            "highlights_percent": self.highlights_percent,
            "shadows_percent": self.shadows_percent,
            "whites_percent": self.whites_percent,
            "blacks_percent": self.blacks_percent,
            "saturation_percent": self.saturation_percent,
            "vibrance_percent": self.vibrance_percent,
            "temperature_percent": self.temperature_percent,
            "tint_percent": self.tint_percent,
            "fade_percent": self.fade_percent,
        }


class AutoColorService:
    WIDTH = 192
    HEIGHT = 108
    FRAME_COUNT = 5

    def __init__(self, tools: FFmpegTools | None = None) -> None:
        self.tools = tools or FFmpegTools.locate()
        self._process_lock = threading.Lock()
        self._active_process: subprocess.Popen[bytes] | None = None

    def analyze(self, media: MediaAsset, clip: TimelineClip) -> AutoColorResult:
        if not self.tools.ffmpeg:
            raise AnalysisError("FFmpeg est introuvable pour analyser la couleur.")
        if not media.is_online or not media.has_video:
            raise AnalysisError("La vidéo sélectionnée est indisponible.")
        duration = max(0.04, clip.duration_us / 1_000_000)
        command = [
            self.tools.ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-filter_complex_threads",
            "2",
        ]
        fractions = (0.05, 0.275, 0.5, 0.725, 0.95)
        for fraction in fractions:
            command.extend(["-threads", "2"])
            if not media.is_image:
                source_time = clip.source_in_us / 1_000_000 + duration * fraction
                command.extend(["-ss", f"{source_time:.6f}"])
            command.extend(["-i", media.source_path])
        filters = []
        inputs = []
        for index in range(self.FRAME_COUNT):
            label = f"sample{index}"
            normalization = ",".join(hdr_to_sdr_filters(media))
            if normalization:
                normalization += ","
            filters.append(
                f"[{index}:v:0]{normalization}"
                f"scale={self.WIDTH}:{self.HEIGHT}:"
                f"flags=fast_bilinear,setsar=1,format=rgb24,setpts=PTS-STARTPTS[{label}]"
            )
            inputs.append(f"[{label}]")
        filters.append(
            "".join(inputs) + f"concat=n={self.FRAME_COUNT}:v=1:a=0[color_samples]"
        )
        command.extend([
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[color_samples]",
            "-an",
            "-frames:v",
            str(self.FRAME_COUNT),
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "pipe:1",
        ])
        process = spawn_ffmpeg_process(command)
        with self._process_lock:
            self._active_process = process
        try:
            stdout, stderr = process.communicate(timeout=60)
        except subprocess.TimeoutExpired as exc:
            process.kill()
            process.communicate()
            raise AnalysisError("L’analyse automatique de la couleur a expiré.") from exc
        finally:
            with self._process_lock:
                if self._active_process is process:
                    self._active_process = None
        if process.returncode != 0:
            detail = stderr.decode("utf-8", errors="replace").strip().splitlines()
            raise AnalysisError(
                "Impossible d’analyser la couleur : "
                + (detail[-1] if detail else "décodage vidéo impossible")
            )
        return analyze_rgb_frames(
            stdout,
            width=self.WIDTH,
            height=self.HEIGHT,
        )

    def cancel(self) -> None:
        with self._process_lock:
            process = self._active_process
        if process is not None and process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass


# --------------------------------------------------------------------------
# V0.13.3 : correction calculée sur une SIMULATION exacte du filtre de rendu.
#
# Avant, les réglages proposés étaient prudents puis divisés par deux
# (intensité 50 %) : sur une vidéo de téléphone, presque rien ne changeait.
# Maintenant on reproduit en numpy le filtre ``eq`` de Cuvio (même formules
# que ``engines.visual_effects.color_filters``, sur le YUV « TV » de la vidéo)
# et on cherche les réglages qui donnent réellement le résultat visé :
# noirs à ~4 %, blancs à ~95 %, tons moyens entre 40 et 52 %, gris neutres.

_KR, _KB = 0.2126, 0.0722
_KG = 1.0 - _KR - _KB
BLACK_TARGET = 0.04
WHITE_TARGET = 0.95


def _np():
    try:
        import numpy as np  # type: ignore
    except ImportError as exc:
        raise AnalysisError("NumPy est requis pour la couleur automatique.") from exc
    return np


def eq_parameters(values: dict[str, float]) -> tuple[float, float, float, float, float, float]:
    """(contraste, luminosité, saturation, gamma R, V, B) du filtre ``eq``,
    calculés comme dans ``color_filters``."""

    v = {name: float(values.get(name, default)) for name, default in (
        ("exposure_ev", 0.0), ("contrast_percent", 0.0), ("highlights_percent", 0.0),
        ("shadows_percent", 0.0), ("whites_percent", 0.0), ("blacks_percent", 0.0),
        ("saturation_percent", 100.0), ("vibrance_percent", 0.0),
        ("temperature_percent", 0.0), ("tint_percent", 0.0), ("fade_percent", 0.0))}

    def clip(value, low, high):
        return max(low, min(high, value))

    brightness = clip(v["exposure_ev"] * 0.12 + v["highlights_percent"] * 0.00035
                      + v["shadows_percent"] * 0.0011 + v["whites_percent"] * 0.00025
                      + v["blacks_percent"] * 0.0009 + v["fade_percent"] * 0.0014, -0.75, 0.75)
    contrast = clip(1 + v["contrast_percent"] / 100 + v["highlights_percent"] * 0.0012
                    - v["shadows_percent"] * 0.0007 + v["whites_percent"] * 0.0013
                    - v["blacks_percent"] * 0.0010 - v["fade_percent"] * 0.003, 0.0, 2.0)
    saturation = clip(v["saturation_percent"] / 100 * (1 + v["vibrance_percent"] / 300), 0.0, 2.0)
    tone = v["shadows_percent"] * 0.0035 - v["highlights_percent"] * 0.0015
    gamma_r = clip(1 + tone + v["temperature_percent"] * 0.004 + v["tint_percent"] * 0.002, 0.5, 1.5)
    gamma_g = clip(1 + tone - v["tint_percent"] * 0.004, 0.5, 1.5)
    gamma_b = clip(1 + tone - v["temperature_percent"] * 0.004 + v["tint_percent"] * 0.002,
                   0.5, 1.5)
    return contrast, brightness, saturation, gamma_r, gamma_g, gamma_b


def _rgb_to_yuv(np, rgb):
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    y = _KR * r + _KG * g + _KB * b
    cb = (b - y) / (2 * (1 - _KB))
    cr = (r - y) / (2 * (1 - _KR))
    return np.stack([16 + 219 * y, 128 + 224 * cb, 128 + 224 * cr], axis=-1)


def _yuv_to_rgb(np, yuv):
    y = (yuv[..., 0] - 16) / 219
    cb = (yuv[..., 1] - 128) / 224
    cr = (yuv[..., 2] - 128) / 224
    r = y + 2 * (1 - _KR) * cr
    b = y + 2 * (1 - _KB) * cb
    g = (y - _KR * r - _KB * b) / _KG
    return np.clip(np.stack([r, g, b], axis=-1), 0.0, 1.0)


def _lut(np, contrast, brightness, gamma, weight=0.85):
    v = np.arange(256) / 255.0
    v = contrast * (v - 0.5) + 0.5 + brightness
    curve = v * (1 - weight) + np.power(np.maximum(v, 1e-9), 1.0 / gamma) * weight
    return np.clip(np.floor(256 * np.where(v <= 0, 0.0, curve)), 0, 255)


def simulate_color(rgb, values: dict[str, float]):
    """Image (RGB 0–1) après la correction couleur de Cuvio (filtre ``eq``
    appliqué au YUV de la vidéo)."""

    np = _np()
    contrast, brightness, saturation, gamma_r, gamma_g, gamma_b = eq_parameters(values)
    yuv = np.clip(np.round(_rgb_to_yuv(np, rgb)), 0, 255).astype(np.int32)
    luma = _lut(np, contrast, brightness, gamma_g)
    u = _lut(np, saturation, 0.0, math.sqrt(gamma_b / gamma_g))
    v = _lut(np, saturation, 0.0, math.sqrt(gamma_r / gamma_g))
    out = np.stack([luma[yuv[..., 0]], u[yuv[..., 1]], v[yuv[..., 2]]], axis=-1)
    return _yuv_to_rgb(np, out)


def _luma(rgb):
    return rgb[..., 0] * _KR + rgb[..., 1] * _KG + rgb[..., 2] * _KB


def _cast(np, rgb) -> tuple[float, float]:
    """Dominante des gris : (bleu − rouge, vert − magenta)."""

    red, green, blue = rgb[:, 0], rgb[:, 1], rgb[:, 2]
    return (float(np.mean(blue - red)), float(np.mean(green - (red + blue) / 2.0)))


def _gray_pixels(np, base):
    """Pixels gris de la scène (murs, ciel couvert, vêtements neutres) :
    peu colorés, et groupés autour de la dominante commune (un pull bleu
    pâle ou la peau n'en font pas partie)."""

    luma = _luma(base)
    chroma = base.max(axis=-1) - base.min(axis=-1)
    candidates = base[(luma > 0.16) & (luma < 0.88) & (chroma < 0.16)]
    if len(candidates) < 96:
        return candidates
    vectors = np.stack([candidates[:, 0] - candidates[:, 1],
                        candidates[:, 2] - candidates[:, 1]], axis=-1)
    # Départ : les pixels les plus proches du vrai gris comptent le plus (un
    # grand pull vert d'eau pâle ne doit pas passer pour le mur).
    weights = np.exp(-np.sum(vectors * vectors, axis=1) / (0.03 ** 2))
    centre = (vectors * weights[:, None]).sum(axis=0) / max(1e-9, float(weights.sum()))
    for _ in range(3):
        close = np.linalg.norm(vectors - centre, axis=1) < 0.04
        if np.count_nonzero(close) < 96:
            break
        centre = np.median(vectors[close], axis=0)
    return candidates[np.linalg.norm(vectors - centre, axis=1) < 0.04]


def analyze_rgb_frames(data: bytes, *, width: int, height: int) -> AutoColorResult:
    np = _np()
    frame_size = max(1, int(width) * int(height) * 3)
    frame_count = len(data) // frame_size
    if frame_count <= 0:
        raise AnalysisError("Aucune image n’a pu être analysée.")
    pixels = np.frombuffer(data[: frame_count * frame_size], dtype=np.uint8)
    frames = pixels.reshape((frame_count, int(height), int(width), 3)).astype(
        np.float32
    ) / 255.0
    # Échantillon de pixels commun (rapide) ; percentiles médians par image
    # pour qu'un flash ou un plan noir ne décide pas de toute la correction.
    sample = frames[:, ::2, ::2, :].reshape(frame_count, -1, 3)

    def stats(values: dict[str, float]):
        out = simulate_color(sample, values)
        luma = _luma(out)
        per_frame = np.percentile(luma, [1, 50, 99], axis=1)
        low, mid, high = (float(v) for v in np.median(per_frame, axis=1))
        return out, low, mid, high

    values = {"exposure_ev": 0.0, "contrast_percent": 0.0, "shadows_percent": 0.0,
              "saturation_percent": 100.0, "vibrance_percent": 0.0,
              "temperature_percent": 0.0, "tint_percent": 0.0}
    _out, low, mid, high = stats(values)
    flat = high - low < 0.12           # image presque unie : on n'étire pas
    # 1. Noirs et blancs : contraste et exposition (deux passes de correction
    #    sur la simulation, les réglages ne sont pas parfaitement linéaires).
    if not flat:
        for _ in range(3):
            stretch = (WHITE_TARGET - BLACK_TARGET) / max(0.05, high - low)
            stretch = max(0.92, min(1.35, stretch))
            contrast = (1 + values["contrast_percent"] / 100) * stretch
            values["contrast_percent"] = max(-15.0, min(45.0, (contrast - 1) * 100))
            _out, low, mid, high = stats(values)
            centre_error = (BLACK_TARGET + WHITE_TARGET) / 2 - (low + high) / 2
            if high > 0.985:          # blancs brûlés : on garde les blancs
                centre_error = min(centre_error, WHITE_TARGET - high)
            values["exposure_ev"] = max(-1.5, min(1.5, values["exposure_ev"]
                                                  + centre_error * 0.862 / 0.12))
            _out, low, mid, high = stats(values)
    # 2. Tons moyens (gamma : « Ombres ») entre 40 et 52 %.
    target_mid = min(0.52, max(0.40, mid))
    if abs(mid - target_mid) > 0.01:
        lo_s, hi_s = -30.0, 40.0
        for _ in range(12):
            middle = (lo_s + hi_s) / 2
            trial = dict(values, shadows_percent=middle,
                         exposure_ev=values["exposure_ev"] - middle * 0.0011 / 0.12,
                         contrast_percent=values["contrast_percent"] + middle * 0.07)
            _o, _l, trial_mid, _h = stats(trial)
            if trial_mid < target_mid:
                lo_s = middle
            else:
                hi_s = middle
        shadows = round((lo_s + hi_s) / 2, 1)
        values.update(shadows_percent=shadows,
                      exposure_ev=values["exposure_ev"] - shadows * 0.0011 / 0.12,
                      contrast_percent=values["contrast_percent"] + shadows * 0.07)
    out, low, mid, high = stats(values)
    # 3. Balance des blancs : seulement sur les gris (murs, ciel couvert,
    #    vêtements neutres), jamais sur la peau ni les couleurs franches.
    base = sample.reshape(-1, 3)
    grays = _gray_pixels(np, base)
    count = len(grays)
    confidence = min(1.0, count / max(1.0, len(base) * 0.035))
    if count >= 96:
        grays = grays[:: max(1, count // 4000)]
        ref_cast = _cast(np, simulate_color(grays, values))
        input_cast = _cast(np, grays)
        # Correction partielle (50 %) : une lumière chaude ou un vêtement
        # pâle pris pour du gris ne doivent pas tout faire basculer. On retire
        # une part de la dominante RÉELLE des gris : un gris neutre ne bouge pas.
        strength = 0.5 * confidence
        target = (ref_cast[0] - input_cast[0] * strength,
                  ref_cast[1] - input_cast[1] * strength)
        for name, index, span in (("temperature_percent", 0, 12.0), ("tint_percent", 1, 8.0),
                                  ("temperature_percent", 0, 12.0)):
            low_v, high_v = -span, span
            for _ in range(14):
                middle = (low_v + high_v) / 2
                cast = _cast(np, simulate_color(grays, dict(values, **{name: middle})))
                # Température + : plus chaud (moins de bleu) ; teinte + : magenta.
                if abs(cast[index] - target[index]) < 2e-4:
                    low_v = high_v = middle     # atteint (ou dans l'arrondi 8 bits)
                    break
                if cast[index] > target[index]:
                    low_v = middle
                else:
                    high_v = middle
            values[name] = round((low_v + high_v) / 2, 1)
        out, low, mid, high = stats(values)
    # 4. Saturation : couleurs ternes un peu ravivées, couleurs criardes calmées.
    flat_out = out.reshape(-1, 3)
    saturation_map = (flat_out.max(axis=-1) - flat_out.min(axis=-1)) / np.maximum(
        flat_out.max(axis=-1), 0.06)
    saturation_now = float(np.median(saturation_map))
    if saturation_now < 0.24:
        values["vibrance_percent"] = round(min(30.0, (0.26 - saturation_now) * 160.0), 1)
    elif saturation_now > 0.45:
        values["saturation_percent"] = round(max(85.0, 100.0 - (saturation_now - 0.45) * 50.0), 1)
    values["exposure_ev"] = max(-1.5, min(1.5, values["exposure_ev"]))
    return AutoColorResult(
        exposure_ev=round(values["exposure_ev"], 2),
        contrast_percent=round(values["contrast_percent"], 1),
        highlights_percent=0.0,
        shadows_percent=round(values["shadows_percent"], 1),
        whites_percent=0.0,
        blacks_percent=0.0,
        saturation_percent=round(values["saturation_percent"], 1),
        vibrance_percent=round(values["vibrance_percent"], 1),
        temperature_percent=round(values["temperature_percent"], 1),
        tint_percent=round(values["tint_percent"], 1),
        fade_percent=0.0,
        frames_analyzed=frame_count,
    )
