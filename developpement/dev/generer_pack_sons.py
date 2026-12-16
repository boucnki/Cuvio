"""V0.17.0 : fabrique le pack de sons de départ de Cuvio.

Tous les sons sont synthétisés ici (numpy + scipy) : aucun enregistrement
tiers, aucun extrait de film ou de série. Ils sont livrés sous CC0 (libres
d'utilisation, sans crédit). Le script écrit des .ogg (Vorbis) et le
``catalogue.json`` dans ``resources/sounds/pack``.

    python developpement/dev/generer_pack_sons.py
"""

from __future__ import annotations

import json
import math
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from scipy import signal

SR = 48_000
ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "resources" / "sounds" / "pack"
PACK_VERSION = 4   # V0.17.3 : catégories communes (plus de « synthèse » ni « Mèmes › »)
RNG = np.random.default_rng(1707)


# -- briques -------------------------------------------------------------------

def tt(duration: float) -> np.ndarray:
    return np.arange(int(round(duration * SR))) / SR


def silence(duration: float) -> np.ndarray:
    return np.zeros(int(round(duration * SR)))


def white(n: int, seed: int | None = None) -> np.ndarray:
    rng = RNG if seed is None else np.random.default_rng(seed)
    return rng.uniform(-1.0, 1.0, n)


def colored(n: int, power: float, seed: int | None = None) -> np.ndarray:
    """Bruit coloré : power=1 rose, power=2 brun."""

    spectrum = np.fft.rfft(white(n, seed))
    freqs = np.fft.rfftfreq(n, 1 / SR)
    freqs[0] = freqs[1] if n > 1 else 1.0
    spectrum /= freqs ** (power / 2)
    out = np.fft.irfft(spectrum, n)
    return out / (np.max(np.abs(out)) + 1e-9)


def sos(kind: str, freq, order: int = 2):
    nyq = SR / 2
    if isinstance(freq, (tuple, list)):
        wn = [max(10.0, f) / nyq for f in freq]
        wn = [min(0.99, w) for w in wn]
    else:
        wn = min(0.99, max(10.0, freq) / nyq)
    return signal.butter(order, wn, btype=kind, output="sos")


def lp(x, f, order=2):
    return signal.sosfilt(sos("lowpass", f, order), x)


def hp(x, f, order=2):
    return signal.sosfilt(sos("highpass", f, order), x)


def bp(x, lo, hi, order=2):
    return signal.sosfilt(sos("bandpass", (lo, hi), order), x)


def svf(x: np.ndarray, cutoff, q=0.7, mode: str = "bp") -> np.ndarray:
    """Filtre d'état variable (TPT) à fréquence variable dans le temps."""

    n = len(x)
    cut = np.broadcast_to(np.asarray(cutoff, dtype=float), (n,))
    qs = np.broadcast_to(np.asarray(q, dtype=float), (n,))
    g = np.tan(np.pi * np.clip(cut, 20.0, SR * 0.45) / SR)
    k = 1.0 / np.maximum(0.05, qs)
    a1 = 1.0 / (1.0 + g * (g + k))
    ic1 = ic2 = 0.0
    out = np.empty(n)
    pick = {"lp": 0, "bp": 1, "hp": 2}[mode]
    for i in range(n):
        v3 = x[i] - ic2
        v1 = a1[i] * ic1 + g[i] * a1[i] * v3
        v2 = ic2 + g[i] * v1
        ic1 = 2 * v1 - ic1
        ic2 = 2 * v2 - ic2
        if pick == 0:
            out[i] = v2
        elif pick == 1:
            out[i] = v1
        else:
            out[i] = x[i] - k[i] * v1 - v2
    return out


def phase_of(freq) -> np.ndarray:
    return 2 * np.pi * np.cumsum(np.asarray(freq, dtype=float)) / SR


def sine(freq, duration: float | None = None) -> np.ndarray:
    if np.isscalar(freq):
        return np.sin(2 * np.pi * freq * tt(duration))
    return np.sin(phase_of(freq))


def additive(freq, duration: float | None, weight, limit: float = 16_000.0) -> np.ndarray:
    """Onde à harmoniques limitées : weight(k) donne l'amplitude de l'harmonique k."""

    f = np.full(len(tt(duration)), float(freq)) if np.isscalar(freq) else np.asarray(freq, float)
    phase = phase_of(f)
    top = max(1, int(limit / max(20.0, float(np.min(f)))))
    out = np.zeros(len(f))
    for k in range(1, top + 1):
        w = weight(k)
        if w == 0:
            continue
        out += w * np.sin(k * phase) * (k * f < limit)
    return out


def saw(freq, duration=None, limit=16_000.0):
    return additive(freq, duration, lambda k: 1.0 / k, limit) * 0.6


def square(freq, duration=None, limit=16_000.0):
    return additive(freq, duration, lambda k: (1.0 / k) if k % 2 else 0.0, limit) * 0.8


def env_exp(n: int, decay: float, attack: float = 0.002) -> np.ndarray:
    t = np.arange(n) / SR
    a = np.clip(t / max(attack, 1e-4), 0.0, 1.0)
    return a * np.exp(-t * decay)


def env_adsr(n: int, a: float, d: float, s: float, r: float) -> np.ndarray:
    t = np.arange(n) / SR
    total = n / SR
    out = np.where(t < a, t / max(a, 1e-4), 1.0)
    out = np.where((t >= a) & (t < a + d), 1.0 - (1.0 - s) * (t - a) / max(d, 1e-4), out)
    out = np.where(t >= a + d, s, out)
    rel = total - r
    out = np.where(t > rel, out * np.clip((total - t) / max(r, 1e-4), 0, 1), out)
    return out


def place(target: np.ndarray, sound: np.ndarray, at: float, gain: float = 1.0) -> np.ndarray:
    start = int(round(at * SR))
    end = min(len(target), start + len(sound))
    if end > start:
        target[start:end] += gain * sound[: end - start]
    return target


def mix(*parts: np.ndarray) -> np.ndarray:
    """Somme de sons de longueurs différentes."""

    n = max(len(p) for p in parts)
    return sum(np.pad(p, (0, n - len(p))) for p in parts)


def fit(x: np.ndarray, duration: float) -> np.ndarray:
    n = int(round(duration * SR))
    return np.pad(x, (0, max(0, n - len(x))))[:n]


def midi(note: float) -> float:
    return 440.0 * 2 ** ((note - 69) / 12)


def stereo(x: np.ndarray, pan: float = 0.0) -> np.ndarray:
    angle = (pan + 1) * np.pi / 4
    return np.stack([x * np.cos(angle), x * np.sin(angle)]) * math.sqrt(2)


def as_stereo(x: np.ndarray) -> np.ndarray:
    return x if x.ndim == 2 else np.stack([x, x])


def reverb(x: np.ndarray, rt60: float = 1.2, mix: float = 0.25, bright: float = 6000.0,
           seed: int = 5, predelay: float = 0.012) -> np.ndarray:
    """Salle synthétique (bruit à décroissance exponentielle), stéréo."""

    src = as_stereo(x)
    n_ir = int(SR * min(6.0, rt60 * 1.1))
    t = np.arange(n_ir) / SR
    out = []
    for ch in range(2):
        ir = white(n_ir, seed + ch) * np.exp(-t * 6.9 / rt60)
        ir = lp(ir, bright)
        ir = np.concatenate([np.zeros(int(predelay * SR)), ir])
        ir /= np.sqrt(np.sum(ir ** 2)) + 1e-9
        wet = signal.fftconvolve(src[ch], ir)[: src.shape[1] + len(ir)]
        dry = np.pad(src[ch], (0, len(wet) - src.shape[1]))
        out.append((1 - mix) * dry + mix * wet)
    return np.stack(out)


def trim_tail(x: np.ndarray, floor_db: float = -60.0, keep: float = 0.05) -> np.ndarray:
    s = as_stereo(x)
    level = np.max(np.abs(s), axis=0)
    limit = np.max(level) * 10 ** (floor_db / 20)
    idx = np.nonzero(level > limit)[0]
    if not len(idx):
        return s
    end = min(s.shape[1], idx[-1] + int(keep * SR))
    return s[:, :end]


def drive(x, amount: float = 2.0):
    return np.tanh(x * amount) / np.tanh(amount)


# -- instruments -----------------------------------------------------------------

def brass_note(note: float, duration: float, *, wah: bool = False, vibrato: float = 0.0,
               bright: float = 2600.0) -> np.ndarray:
    n = int(duration * SR)
    t = np.arange(n) / SR
    f0 = midi(note)
    vib = 1 + vibrato * np.clip(t - 0.25, 0, None) * np.sin(2 * np.pi * 5.2 * t)
    tone = saw(f0 * vib * (1 + 0.004 * np.exp(-t * 20)), limit=12_000)
    amp = env_adsr(n, 0.03, 0.12, 0.8, min(0.25, duration * 0.4))
    if wah:
        cutoff = 300 + 1700 * np.sin(np.pi * np.clip(t / duration, 0, 1)) ** 0.7
    else:
        cutoff = 400 + bright * env_adsr(n, 0.04, 0.2, 0.6, 0.2)
    return svf(tone, cutoff, q=1.1, mode="lp") * amp


def tom(f_start, f_end, decay, duration=0.6):
    n = int(duration * SR)
    t = np.arange(n) / SR
    f = f_end + (f_start - f_end) * np.exp(-t * 18)
    body = np.sin(phase_of(f)) * env_exp(n, decay)
    stick = hp(white(n), 1500) * env_exp(n, 90)
    return body + 0.35 * stick


def kick(duration=0.5):
    n = int(duration * SR)
    t = np.arange(n) / SR
    f = 48 + 110 * np.exp(-t * 30)
    return np.sin(phase_of(f)) * env_exp(n, 7) + 0.2 * lp(white(n), 3000) * env_exp(n, 120)


def snare(duration=0.35, seed=None):
    n = int(duration * SR)
    tone = sine(190, duration) * env_exp(n, 30)
    rattle = bp(white(n, seed), 1200, 9000) * env_exp(n, 16)
    return 0.6 * tone + rattle


def cymbal(duration=1.4, decay=3.0, seed=None):
    n = int(duration * SR)
    metal = sum(np.sign(np.sin(2 * np.pi * f * tt(duration)))
                for f in (205.3, 304.4, 369.6, 522.7, 540.0, 800.0))
    noise = white(n, seed)
    mix = hp(0.5 * metal / 6 + noise, 5000, order=4)
    return mix * env_exp(n, decay, attack=0.001)


def hihat(duration=0.12):
    return cymbal(duration, decay=40)


def clap(seed: int, center: float = 1500.0, decay: float = 9.0) -> np.ndarray:
    n = int(0.12 * SR)
    noise = white(n, seed)
    burst = bp(noise, center * 0.6, center * 1.8)
    t = np.arange(n) / SR
    # Trois micro-claquements (les doigts qui touchent la paume).
    env = sum(np.exp(-np.clip(t - d, 0, None) * 1000 / decay) * (t >= d)
              for d in (0.0, 0.004, 0.009))
    return burst * env


def bell(freq: float, duration: float, *, decay: float = 2.5, ratios=None) -> np.ndarray:
    ratios = ratios or [(1.0, 1.0), (2.0, 0.6), (2.76, 0.45), (5.40, 0.25), (8.93, 0.12)]
    n = int(duration * SR)
    out = np.zeros(n)
    for ratio, amp in ratios:
        out += amp * sine(freq * ratio, duration) * env_exp(n, decay * (0.7 + ratio * 0.3), 0.001)
    return out


def chip(note_freq: float, duration: float, *, duty_square: bool = True, decay: float = 0.0):
    n = int(duration * SR)
    wave = square(note_freq, duration, limit=14_000) if duty_square else sine(note_freq, duration)
    env = np.exp(-np.arange(n) / SR * decay) if decay else np.ones(n)
    return wave * env * env_adsr(n, 0.002, 0.0, 1.0, 0.01)


def formant_voice(f0, duration, formants, seed=0):
    """Voix « chœur » : dents de scie désaccordées passées dans des formants."""

    n = int(duration * SR)
    t = np.arange(n) / SR
    rng = np.random.default_rng(seed)
    src = np.zeros(n)
    for _ in range(5):
        detune = 1 + rng.normal(0, 0.004)
        vib = 1 + 0.006 * np.sin(2 * np.pi * rng.uniform(4.5, 5.8) * t + rng.uniform(0, 6))
        src += saw(f0 * detune * vib, limit=9000)
    out = np.zeros(n)
    for freq, width, gain in formants:
        out += gain * bp(src, freq - width / 2, freq + width / 2)
    return out


# -- les sons --------------------------------------------------------------------

SOUNDS: list[dict] = []


def sound(key, title, category, tags, *, level=-14.0, pack=None):
    def deco(fn):
        SOUNDS.append({"key": key, "title": title, "category": category, "tags": tags,
                       "level": level, "make": fn})
        return fn
    return deco


# Mèmes & comique ---------------------------------------------------------------

@sound("disque-raye", "Disque rayé", "memes",
       ["record scratch", "scratch", "platine", "vinyle", "stop", "dj", "arret", "freeze frame"])
def _():
    dur_src = 3.0
    n = int(dur_src * SR)
    t = np.arange(n) / SR
    music = (saw(midi(57) * (1 + 0.002 * np.sin(2 * np.pi * 3 * t)), dur_src) +
             0.7 * saw(midi(64), dur_src) + 0.5 * saw(midi(69), dur_src))
    music = lp(music, 5000) + 0.25 * bp(white(n, 3), 800, 6000)
    out_len = 0.9
    m = int(out_len * SR)
    tm = np.arange(m) / SR
    # Mouvement de la main : avant, arrière rapide, avant, arrière, lâché.
    speed = (1.0 * (tm < 0.06) + (tm >= 0.06) * 2.6 * np.sin(2 * np.pi * 3.6 * (tm - 0.06))
             * np.exp(-(tm - 0.06) * 1.4))
    pos = 1.2 * SR + np.cumsum(speed)
    pos = np.clip(pos, 0, n - 2)
    out = np.interp(pos, np.arange(n), music)
    brightness = 400 + 3000 * np.clip(np.abs(speed), 0, 2) / 2
    out = svf(out, brightness, q=0.9, mode="lp") * np.clip(np.abs(speed) * 1.5, 0, 1) ** 0.6
    out *= np.clip((out_len - tm) / 0.08, 0, 1)
    crackle = (RNG.random(m) > 0.9985) * white(m) * 0.8
    return out + crackle


@sound("trombone-triste", "Trombone triste (wah wah waaah)", "memes",
       ["sad trombone", "echec", "fail", "rate", "perdu", "dommage", "wah wah", "loose"])
def _():
    notes = [(62, 0.42), (61, 0.42), (60, 0.42), (59, 1.5)]
    out = np.zeros(int(3.2 * SR))
    at = 0.0
    for i, (note, d) in enumerate(notes):
        last = i == len(notes) - 1
        place(out, brass_note(note - 12, d, wah=True, vibrato=0.06 if last else 0.0), at)
        at += d * 0.96 if not last else d
    return reverb(out, rt60=0.9, mix=0.18)


@sound("ba-dum-tss", "Ba dum tss (blague)", "memes",
       ["rimshot", "blague", "joke", "batterie", "drum", "badum", "humour", "tss"])
def _():
    out = np.zeros(int(1.6 * SR))
    place(out, mix(tom(240, 160, 14), 0.5 * snare(0.3, 1)), 0.0, 0.9)
    place(out, mix(tom(170, 110, 12), 0.3 * kick()), 0.17)
    place(out, mix(0.55 * cymbal(1.2, 2.6, 4), 0.4 * snare(0.3, 2)), 0.42)
    return reverb(out, rt60=0.6, mix=0.15)


@sound("boing", "Boing (ressort)", "memes",
       ["ressort", "spring", "saut", "rebond", "cartoon", "dessin anime", "bounce"])
def _():
    d = 1.0
    n = int(d * SR)
    t = np.arange(n) / SR
    f = 180 + 160 * (1 - np.exp(-t * 25)) + 70 * np.sin(2 * np.pi * 14 * t) * np.exp(-t * 3.5)
    tone = np.sin(phase_of(f)) + 0.35 * np.sin(2 * phase_of(f)) + 0.15 * np.sin(3 * phase_of(f))
    twang = svf(tone, 900 + 1500 * np.exp(-t * 6), q=3, mode="lp")
    return twang * env_exp(n, 3.2, 0.004)


@sound("sifflet-montant", "Sifflet à coulisse (montée)", "memes",
       ["slide whistle", "sifflet", "monter", "cartoon", "up", "envol"], level=-17)
def _():
    d = 0.9
    n = int(d * SR)
    t = np.arange(n) / SR
    f = 500 * (2800 / 500) ** (t / d) * (1 + 0.01 * np.sin(2 * np.pi * 6 * t))
    tone = np.sin(phase_of(f)) + 0.08 * np.sin(2 * phase_of(f))
    breath = svf(white(n, 9), f, q=8) * 0.25
    return (tone + breath) * env_adsr(n, 0.04, 0.0, 1.0, 0.08)


@sound("sifflet-descendant", "Sifflet à coulisse (chute)", "memes",
       ["slide whistle", "sifflet", "chute", "tomber", "cartoon", "down", "fall"], level=-17)
def _():
    d = 1.1
    n = int(d * SR)
    t = np.arange(n) / SR
    f = 2600 * (380 / 2600) ** (t / d) * (1 + 0.012 * np.sin(2 * np.pi * 5.5 * t))
    tone = np.sin(phase_of(f)) + 0.08 * np.sin(2 * phase_of(f))
    breath = svf(white(n, 10), f, q=8) * 0.25
    return (tone + breath) * env_adsr(n, 0.03, 0.0, 1.0, 0.1)


@sound("pouet", "Pouet (klaxon de clown)", "memes",
       ["klaxon", "clown", "horn", "honk", "pouet pouet", "nez", "cirque"])
def _():
    out = np.zeros(int(0.9 * SR))
    for at, d in ((0.0, 0.22), (0.3, 0.38)):
        n = int(d * SR)
        t = np.arange(n) / SR
        f = 340 * (1 + 0.04 * (1 - np.exp(-t * 30)))
        reed = additive(f, None, lambda k: (1.0 / k) * (1 if k % 3 else 0.4), 9000)
        honk = 0.7 * bp(reed, 600, 2000) + 0.3 * reed
        place(out, drive(honk, 2.5) * env_adsr(n, 0.01, 0.05, 0.85, 0.05), at)
    return out


@sound("corne-de-brume", "Corne de brume (air horn)", "memes",
       ["air horn", "airhorn", "klaxon", "mlg", "victoire", "hype", "corne"], level=-13)
def _():
    out = np.zeros(int(1.7 * SR))
    for at, d in ((0.0, 0.16), (0.22, 0.16), (0.44, 1.05)):
        n = int(d * SR)
        t = np.arange(n) / SR
        bend = 1 - 0.05 * np.exp(-t * 25)
        chord = sum(saw(f * bend * (1 + det), limit=11_000)
                    for f in (466.2, 587.3, 698.5) for det in (-0.004, 0.0, 0.005))
        blast = drive(hp(chord, 250) * 0.5, 3.0)
        place(out, blast * env_adsr(n, 0.008, 0.02, 0.9, 0.04), at)
    return reverb(out, rt60=0.8, mix=0.15)


@sound("criquets", "Criquets (silence gênant)", "memes",
       ["crickets", "grillons", "silence", "gene", "awkward", "personne", "nuit"], level=-18)
def _():
    d = 4.0
    n = int(d * SR)
    t = np.arange(n) / SR
    out = np.zeros((2, n))
    for i, (f, rate, period, length, pan) in enumerate(
            ((4400, 30, 0.75, 0.22, -0.5), (4900, 34, 0.9, 0.18, 0.4), (4150, 28, 1.3, 0.3, 0.1))):
        chirp = np.sin(2 * np.pi * f * t) * (0.5 + 0.5 * np.sin(2 * np.pi * rate * t)) ** 3
        gate = (np.mod(t + i * 0.37, period) < length).astype(float)
        gate = lp(gate, 60)
        out += stereo(chirp * gate * (0.8 if i < 2 else 0.4), pan)
    night = stereo(lp(colored(n, 1.0, 11), 2000) * 0.05)
    fade = env_adsr(n, 0.2, 0.0, 1.0, 0.6)
    return (out + night) * fade


@sound("dun-dun-dun", "Dun dun DUUUN (drame)", "suspense",
       ["dramatique", "drama", "choc", "revelation", "suspense", "dun dun", "stinger", "orchestre"],
       level=-12)
def _():
    out = np.zeros(int(3.4 * SR))
    chords = [((50, 53, 57, 62), 0.0, 0.32), ((49, 52, 56, 61), 0.42, 0.32), ((38, 45, 50, 53), 0.85, 2.0)]
    for notes, at, d in chords:
        stab = sum(brass_note(nn, d, bright=3200) for nn in notes)
        place(out, stab * 0.5, at)
        place(out, 0.9 * tom(95, 55, 5, 1.2), at)
    return reverb(out, rt60=1.8, mix=0.25)


@sound("tic-tac", "Tic-tac d'horloge", "memes",
       ["horloge", "clock", "attente", "temps", "tic tac", "waiting", "montre", "suspense"], level=-18)
def _():
    d = 4.0
    out = np.zeros(int(d * SR))
    for i in range(8):
        n = int(0.06 * SR)
        click = white(n, 20 + i) * env_exp(n, 400)
        freq = 3400 if i % 2 == 0 else 2500
        tick = svf(click, freq, q=14) * 3 + 0.3 * svf(click, 900, q=4)
        place(out, tick, 0.05 + i * 0.5)
    return reverb(out, rt60=0.4, mix=0.12)


@sound("pop", "Pop", "memes", ["pop", "bulle", "apparition", "bouchon", "bloop", "plop"], level=-17)
def _():
    d = 0.25
    n = int(d * SR)
    t = np.arange(n) / SR
    f = 280 + 900 * np.exp(-t * 90)
    return np.sin(phase_of(f)) * env_exp(n, 26, 0.001) + 0.2 * hp(white(n), 2000) * env_exp(n, 300)


@sound("bulles", "Bulles", "memes", ["bulles", "bubbles", "eau", "bloup", "aquarium", "plongee"],
       level=-18)
def _():
    d = 2.0
    out = np.zeros(int(d * SR))
    rng = np.random.default_rng(31)
    for _ in range(14):
        at = rng.uniform(0.0, 1.6)
        f0 = rng.uniform(380, 950)
        n = int(0.12 * SR)
        t = np.arange(n) / SR
        f = f0 * (1 + 3.5 * t / 0.12)
        place(out, np.sin(phase_of(f)) * env_exp(n, 30, 0.003), at, rng.uniform(0.4, 1.0))
    return reverb(out, rt60=0.5, mix=0.2)


@sound("gong", "Gong", "memes", ["gong", "asie", "annonce", "meditation", "fin", "solennel"],
       level=-15)
def _():
    d = 6.0
    n = int(d * SR)
    t = np.arange(n) / SR
    base = 98.0
    out = np.zeros(n)
    for ratio, amp, dec in ((1.0, 1.0, 0.7), (1.47, 0.6, 0.9), (2.09, 0.5, 1.0), (2.56, 0.45, 1.2),
                            (3.30, 0.35, 1.5), (4.11, 0.25, 1.8), (5.43, 0.18, 2.2), (6.8, 0.1, 2.6)):
        bloom = 1 - np.exp(-t * (14 / ratio))
        out += amp * np.sin(2 * np.pi * base * ratio * t * (1 + 0.0015 * np.sin(2 * np.pi * 0.7 * t))) \
            * bloom * np.exp(-t * dec)
    strike = lp(white(n, 41), 1500) * env_exp(n, 40)
    return reverb(out + 0.3 * strike, rt60=2.5, mix=0.25)


@sound("ding-boxe", "Cloche de boxe (ding ding ding)", "memes",
       ["boxe", "ring", "round", "combat", "cloche", "fight", "match"], level=-14)
def _():
    out = np.zeros(int(2.4 * SR))
    for i in range(3):
        place(out, bell(1180, 1.6, decay=2.2,
                        ratios=[(1.0, 1.0), (2.32, 0.5), (4.25, 0.3), (6.63, 0.18)]), i * 0.24, 0.8)
    return reverb(out, rt60=1.0, mix=0.2)


@sound("roulement-tambour", "Roulement de tambour", "memes",
       ["drumroll", "tambour", "suspense", "annonce", "resultat", "roulement", "attente"], level=-13)
def _():
    d = 4.0
    out = np.zeros(int(d * SR))
    roll_end = 2.6
    count = int(roll_end * 26)
    rng = np.random.default_rng(5)
    for i in range(count):
        at = i / 26 + rng.normal(0, 0.003)
        crescendo = 0.25 + 0.75 * (i / count) ** 1.5
        place(out, snare(0.12, 100 + i), max(0, at), crescendo * rng.uniform(0.75, 1.0))
    place(out, 1.2 * kick(0.8), roll_end + 0.03)
    place(out, 0.9 * cymbal(1.5, 2.2, 7), roll_end + 0.03)
    return reverb(out, rt60=0.9, mix=0.18)


@sound("cha-ching", "Cha-ching (caisse enregistreuse)", "memes",
       ["caisse", "argent", "money", "cash", "vente", "ching", "paye", "riche"], level=-15)
def _():
    out = np.zeros(int(1.6 * SR))
    clunk = lp(white(int(0.08 * SR), 50), 1500) * env_exp(int(0.08 * SR), 60)
    place(out, clunk, 0.0)
    drawer = bp(white(int(0.25 * SR), 51), 300, 2000) * env_adsr(int(0.25 * SR), 0.02, 0.1, 0.4, 0.1)
    place(out, drawer * 0.4, 0.05)
    place(out, bell(2093, 1.3, decay=3.0, ratios=[(1, 1), (2.4, 0.5), (3.9, 0.3), (5.8, 0.2)]), 0.17)
    rng = np.random.default_rng(52)
    for _ in range(22):
        f = rng.uniform(3500, 8500)
        place(out, sine(f, 0.06) * env_exp(int(0.06 * SR), 70), 0.2 + rng.uniform(0, 0.5),
              rng.uniform(0.05, 0.2))
    return reverb(out, rt60=0.5, mix=0.15)


# Réactions ---------------------------------------------------------------------

@sound("applaudissements", "Applaudissements", "reactions",
       ["applause", "bravo", "public", "foule", "clap", "ovation", "succes", "fin"], level=-15)
def _():
    d = 5.0
    n = int(d * SR)
    out = np.zeros((2, n))
    rng = np.random.default_rng(60)
    for person in range(45):
        rate = rng.uniform(3.6, 5.4)
        pan = rng.uniform(-0.9, 0.9)
        center = rng.uniform(900, 2600)
        gain = rng.uniform(0.3, 1.0)
        mono = np.zeros(n)
        at = rng.uniform(0.0, 0.5)
        while at < d - 0.2:
            place(mono, clap(int(rng.integers(1 << 30)), center, rng.uniform(6, 12)), at,
                  gain * rng.uniform(0.7, 1.0))
            at += 1 / rate + rng.normal(0, 0.012)
        out += stereo(mono, pan)
    shape = env_adsr(n, 0.5, 0.0, 1.0, 1.6)
    return reverb(out * shape, rt60=1.1, mix=0.2)


@sound("applaudissement-lent", "Applaudissement lent (ironique)", "reactions",
       ["slow clap", "ironie", "bravo", "seul", "clap", "ironique", "felicitations"], level=-15)
def _():
    out = np.zeros(int(6.0 * SR))
    at = 0.1
    for i in range(6):
        place(out, clap(700 + i, 1300, 14), at)
        at += 0.95 - i * 0.02
    return reverb(out, rt60=1.8, mix=0.35, predelay=0.03)


@sound("tada", "Ta-da ! (fanfare)", "reactions",
       ["tada", "fanfare", "victoire", "presentation", "voila", "magie", "succes", "trompette"],
       level=-13)
def _():
    out = np.zeros(int(2.6 * SR))
    for at, notes, d in ((0.0, (60, 64, 67), 0.14), (0.16, (65, 69, 72), 1.9)):
        chord = sum(brass_note(nn, d, bright=3800) for nn in notes)
        place(out, chord * 0.6, at)
    place(out, 0.5 * cymbal(1.6, 2.0, 3), 0.16)
    place(out, 0.8 * kick(), 0.16)
    return reverb(out, rt60=1.2, mix=0.2)


@sound("bonne-reponse", "Bonne réponse (ding)", "reactions",
       ["correct", "juste", "valide", "quiz", "ding", "bravo", "oui", "reussi"], level=-16)
def _():
    out = np.zeros(int(1.6 * SR))
    place(out, bell(midi(84), 1.3, decay=3.5), 0.0, 0.7)
    place(out, bell(midi(88), 1.3, decay=3.0), 0.12, 0.8)
    return reverb(out, rt60=0.8, mix=0.2)


@sound("mauvaise-reponse", "Mauvaise réponse (buzzer)", "reactions",
       ["faux", "erreur", "wrong", "buzzer", "non", "quiz", "rate", "echec"], level=-16)
def _():
    d = 0.9
    n = int(d * SR)
    tone = square(110, d, 6000) + square(116.5, d, 6000)
    return drive(lp(tone, 2500) * 0.6, 1.8) * env_adsr(n, 0.01, 0.0, 1.0, 0.06)


@sound("choeur-celeste", "Chœur céleste (aaah)", "reactions",
       ["ange", "choir", "aaah", "paradis", "divin", "revelation", "miracle", "lumiere"], level=-15)
def _():
    d = 3.2
    n = int(d * SR)
    formants = [(800, 260, 1.0), (1150, 220, 0.6), (2900, 400, 0.25), (3300, 400, 0.15)]
    pad = sum(formant_voice(midi(nn), d, formants, seed=nn) for nn in (60, 64, 67, 72))
    sparkle = bell(midi(96), d, decay=1.2) * 0.08
    return reverb((pad + sparkle) * env_adsr(n, 0.35, 0.3, 0.85, 1.0), rt60=2.6, mix=0.35)


# Transitions -------------------------------------------------------------------

def whoosh(duration, lo, hi, *, seed, pan_sweep=True, q=1.2, power=1.0):
    n = int(duration * SR)
    t = np.arange(n) / SR
    shape = np.sin(np.pi * t / duration) ** 2
    cutoff = lo + (hi - lo) * shape
    noise = colored(n, power, seed)
    body = svf(noise, cutoff, q=q) * (shape ** 1.5)
    if not pan_sweep:
        return body
    pan = np.linspace(-0.7, 0.7, n)
    angle = (pan + 1) * np.pi / 4
    return np.stack([body * np.cos(angle), body * np.sin(angle)]) * math.sqrt(2)


@sound("whoosh", "Whoosh", "transitions",
       ["whoosh", "swoosh", "transition", "passage", "vent", "rapide", "mouvement"])
def _():
    return whoosh(0.9, 250, 3200, seed=70)


@sound("whoosh-rapide", "Swoosh rapide", "transitions",
       ["swoosh", "whoosh", "rapide", "fast", "transition", "coupe", "swipe"])
def _():
    return whoosh(0.38, 600, 6000, seed=71, q=1.5)


@sound("whoosh-grave", "Whoosh grave", "transitions",
       ["whoosh", "lourd", "grave", "cinema", "transition", "bass", "passage"], level=-13)
def _():
    return whoosh(1.5, 90, 1300, seed=72, q=1.0, power=1.6)


@sound("montee-tension", "Montée de tension (riser)", "transitions",
       ["riser", "montee", "tension", "build up", "suspense", "crescendo", "avant", "drop"],
       level=-14)
def _():
    d = 3.0
    n = int(d * SR)
    t = np.arange(n) / SR
    x = t / d
    noise = svf(white(n, 80), 300 * (9000 / 300) ** x, q=1.6) * x ** 1.8
    pitch = 2 ** (x * 1.0)
    tone = sum(saw(midi(nn) * pitch, limit=10_000) for nn in (45, 52, 57)) * 0.25
    tone = lp(tone, 4000) * x ** 2
    tremolo = 1 + 0.3 * np.sin(2 * np.pi * (4 + 12 * x) * t)
    out = (noise + tone) * tremolo
    out[-int(0.01 * SR):] *= np.linspace(1, 0, int(0.01 * SR))
    return reverb(out, rt60=1.2, mix=0.2)


@sound("montee-courte", "Montée courte", "transitions",
       ["riser", "montee", "court", "rapide", "transition", "build"], level=-15)
def _():
    d = 1.4
    n = int(d * SR)
    t = np.arange(n) / SR
    x = t / d
    noise = svf(white(n, 81), 500 * (10_000 / 500) ** x, q=2.0) * x ** 1.5
    tone = sine(600 * 2 ** (x * 1.5)) * 0.25 * x ** 2
    out = noise + tone
    out[-int(0.008 * SR):] *= np.linspace(1, 0, int(0.008 * SR))
    return out


@sound("descente", "Descente (downlifter)", "transitions",
       ["downlifter", "descente", "chute", "apres", "fin", "drop", "retombee"], level=-15)
def _():
    d = 2.2
    n = int(d * SR)
    t = np.arange(n) / SR
    x = t / d
    noise = svf(white(n, 82), 8000 * (200 / 8000) ** x, q=1.4) * (1 - x) ** 1.5
    thump = 0.8 * tom(120, 45, 4, d)
    return reverb(noise + thump, rt60=1.5, mix=0.25)


@sound("rembobinage", "Rembobinage", "transitions",
       ["rewind", "rembobiner", "retour", "arriere", "flashback", "cassette", "vhs"], level=-15)
def _():
    src_d = 6.0
    n = int(src_d * SR)
    t = np.arange(n) / SR
    melody = np.zeros(n)
    for i, nn in enumerate((60, 64, 67, 72, 67, 64, 62, 65, 69, 74, 69, 65)):
        place(melody, saw(midi(nn), 0.45) * env_exp(int(0.45 * SR), 4), i * 0.48)
    beat = np.zeros(n)
    for i in range(12):
        place(beat, kick(0.4), i * 0.5)
        place(beat, 0.4 * hihat(), i * 0.5 + 0.25)
    music = lp(melody, 5000) * 0.4 + beat * 0.6
    d = 1.4
    m = int(d * SR)
    tm = np.arange(m) / SR
    speed = -(1.5 + 4.5 * np.clip(tm / 0.25, 0, 1)) * (1 + 0.12 * np.sin(2 * np.pi * 7 * tm))
    pos = np.clip(5.5 * SR + np.cumsum(speed), 0, n - 2)
    out = np.interp(pos, np.arange(n), music)
    out = lp(hp(out, 400), 7000)
    hiss = hp(white(m, 83), 3000) * 0.08
    return (out + hiss) * env_adsr(m, 0.02, 0.0, 1.0, 0.12)


@sound("arret-cassette", "Arrêt de cassette (tape stop)", "transitions",
       ["tape stop", "arret", "ralenti", "panne", "coupure", "stop", "vinyle", "freeze"], level=-14)
def _():
    src_d = 4.0
    n = int(src_d * SR)
    music = np.zeros(n)
    for i in range(8):
        place(music, kick(0.45), i * 0.5)
        place(music, 0.5 * snare(0.2, 90 + i), i * 0.5 + 0.25)
    for i, nn in enumerate((57, 60, 64, 57, 60, 65, 57, 62)):
        place(music, 0.35 * lp(saw(midi(nn), 0.5), 3000) * env_exp(int(0.5 * SR), 3), i * 0.5)
    d = 1.6
    m = int(d * SR)
    tm = np.arange(m) / SR
    speed = np.where(tm < 0.35, 1.0, np.clip(1 - (tm - 0.35) / 1.0, 0, 1) ** 1.6)
    pos = np.clip(0.2 * SR + np.cumsum(speed), 0, n - 2)
    out = np.interp(pos, np.arange(n), music)
    return svf(out, 300 + 8000 * speed ** 2, q=0.7, mode="lp")


@sound("glitch", "Glitch numérique", "transitions",
       ["glitch", "bug", "numerique", "erreur", "digital", "corruption", "cyber", "hack"], level=-15)
def _():
    d = 0.8
    out = np.zeros(int(d * SR))
    rng = np.random.default_rng(90)
    at = 0.0
    while at < d - 0.05:
        length = rng.uniform(0.02, 0.07)
        kind = rng.integers(3)
        if kind == 0:
            piece = square(rng.uniform(150, 1400), length, 12_000)
        elif kind == 1:
            piece = white(int(length * SR)) * 0.7
        else:
            piece = sine(rng.uniform(2000, 6000), length)
        reps = int(rng.integers(1, 4))
        piece = np.tile(piece[: int(len(piece) / reps) + 1], reps)
        place(out, piece * 0.6, at)
        at += length + rng.uniform(0.0, 0.03)
    crushed = np.round(out * 12) / 12
    return crushed * env_adsr(len(out), 0.002, 0.0, 1.0, 0.05)


@sound("laser", "Laser / zap", "transitions",
       ["laser", "zap", "pew", "science fiction", "tir", "rayon", "sci-fi"], level=-16)
def _():
    d = 0.35
    n = int(d * SR)
    t = np.arange(n) / SR
    f = 2400 * (180 / 2400) ** (t / d)
    fm = np.sin(phase_of(f) + 2.5 * np.sin(phase_of(f * 1.5)))
    return fm * env_exp(n, 8, 0.002)


@sound("ralenti", "Passage au ralenti", "transitions",
       ["ralenti", "slow motion", "slowmo", "temps", "dramatique", "bwoom", "arret du temps"],
       level=-14)
def _():
    d = 2.4
    n = int(d * SR)
    t = np.arange(n) / SR
    drop = 2 ** (-1.2 * np.clip(t / 1.6, 0, 1))
    chord = sum(saw(midi(nn) * drop, limit=8000) for nn in (40, 47, 52)) * 0.4
    chord = svf(chord, 3000 * drop ** 2.5 + 150, q=0.8, mode="lp")
    noise = svf(white(n, 91), 5000 * drop ** 3 + 120, q=1.2) * 0.6
    return reverb((chord + noise) * env_adsr(n, 0.01, 0.4, 0.6, 0.9), rt60=2.0, mix=0.3)


# Impacts -----------------------------------------------------------------------

@sound("boom-grave", "Boom grave (sub drop)", "impacts",
       ["boom", "sub", "drop", "basse", "impact", "grave", "bass", "808"], level=-11)
def _():
    d = 2.0
    n = int(d * SR)
    t = np.arange(n) / SR
    f = 32 + 70 * np.exp(-t * 2.5)
    body = drive(np.sin(phase_of(f)) * env_exp(n, 1.6, 0.003), 1.6)
    hit = lp(white(n, 100), 2500) * env_exp(n, 30)
    return body + 0.35 * hit


@sound("impact-cinema", "Impact cinéma (braam)", "impacts",
       ["braam", "trailer", "cinema", "impact", "epique", "bande annonce", "inception", "lourd"],
       level=-11)
def _():
    d = 3.5
    n = int(d * SR)
    t = np.arange(n) / SR
    voices = sum(saw(f * (1 + det), d, limit=7000)
                 for f in (55.0, 82.41, 110.0, 130.81) for det in (-0.006, 0.0, 0.007))
    cutoff = 200 + 2200 * np.exp(-t * 1.6)
    brass = svf(drive(voices * 0.25, 2.5), cutoff, q=0.9, mode="lp")
    hit = kick(1.0) * 1.2
    return reverb(fit(brass * env_adsr(n, 0.01, 0.3, 0.7, 1.8), d) + fit(hit, d), rt60=2.4, mix=0.25)


@sound("choc", "Choc", "impacts", ["choc", "impact", "coup", "hit", "frappe", "bam", "thud"],
       level=-12)
def _():
    d = 0.8
    n = int(d * SR)
    return 0.8 * tom(140, 55, 7, d) + 0.6 * lp(white(n, 101), 3000) * env_exp(n, 30)


@sound("coup-de-poing", "Coup de poing", "impacts",
       ["punch", "poing", "frapper", "bagarre", "combat", "coup", "fight", "baston"], level=-12)
def _():
    d = 0.45
    n = int(d * SR)
    t = np.arange(n) / SR
    thump = np.sin(phase_of(55 + 110 * np.exp(-t * 35))) * env_exp(n, 14)
    crack = hp(white(n, 102), 1800) * env_exp(n, 160)
    slap = bp(white(n, 103), 400, 1600) * env_exp(n, 45)
    return drive(thump + 0.6 * crack + 0.7 * slap, 1.5)


@sound("gifle", "Gifle", "impacts", ["slap", "gifle", "claque", "baffe", "tarte"], level=-14)
def _():
    d = 0.35
    n = int(d * SR)
    crack = bp(white(n, 104), 1200, 7000) * env_exp(n, 60, 0.0005)
    body = bp(white(n, 105), 300, 1200) * env_exp(n, 35)
    return reverb(crack + 0.5 * body, rt60=0.35, mix=0.15)


@sound("explosion", "Explosion", "impacts",
       ["explosion", "boum", "bombe", "kaboom", "detruit", "explose", "blast"], level=-11)
def _():
    d = 3.5
    n = int(d * SR)
    t = np.arange(n) / SR
    noise = colored(n, 0.8, 106)
    body = svf(noise, 5500 * np.exp(-t * 1.8) + 120, q=0.7, mode="lp") * env_exp(n, 1.3, 0.004)
    sub = np.sin(phase_of(30 + 50 * np.exp(-t * 5))) * env_exp(n, 2.2, 0.003)
    crackle = np.zeros(n)
    rng = np.random.default_rng(107)
    for _ in range(60):
        at = rng.uniform(0.05, 2.0)
        m = int(0.01 * SR)
        place(crackle, hp(white(m), 2000) * env_exp(m, 500), at, rng.uniform(0.1, 0.5) * math.exp(-at))
    return reverb(drive(body * 1.4 + sub, 1.8) + crackle, rt60=1.6, mix=0.2)


@sound("tonnerre", "Tonnerre", "impacts",
       ["tonnerre", "orage", "eclair", "thunder", "storm", "foudre"], level=-13)
def _():
    d = 5.0
    n = int(d * SR)
    t = np.arange(n) / SR
    crack = hp(white(n, 108), 1200) * env_exp(n, 12, 0.002)
    lfo = lp(np.abs(white(n, 109)), 3) * 30
    rumble = lp(colored(n, 2.0, 110), 220) * np.clip(lfo, 0, 1.5) * env_adsr(n, 0.15, 0.6, 0.6, 2.5)
    return reverb(0.5 * crack + 1.2 * rumble, rt60=2.5, mix=0.3)


@sound("chute", "Chute lourde", "impacts",
       ["chute", "tomber", "fall", "thud", "sol", "boum", "gamelle"], level=-13)
def _():
    d = 0.8
    n = int(d * SR)
    out = np.zeros(n)
    place(out, tom(110, 50, 10, 0.6), 0.0)
    place(out, 0.5 * lp(white(int(0.3 * SR), 111), 1200) * env_exp(int(0.3 * SR), 25), 0.0)
    place(out, 0.4 * tom(90, 45, 18, 0.3), 0.12)
    return out


@sound("grondement", "Grondement", "impacts",
       ["grondement", "rumble", "tremblement", "terre", "menace", "seisme"], level=-14)
def _():
    d = 3.0
    n = int(d * SR)
    return lp(colored(n, 2.0, 112), 160, order=4) * env_adsr(n, 0.1, 0.0, 1.0, 1.6)


# Suspense & drame ----------------------------------------------------------------

@sound("drone-suspense", "Nappe de suspense", "suspense",
       ["drone", "suspense", "angoisse", "tension", "thriller", "inquietant", "nappe"], level=-17)
def _():
    d = 7.0
    n = int(d * SR)
    t = np.arange(n) / SR
    tone = (sine(55, d) + sine(58.27, d) * 0.8 + 0.5 * saw(110 * (1 + 0.002 * np.sin(2 * np.pi * 0.3 * t))))
    tone = lp(tone, 900)
    air = svf(white(n, 120), 600 + 400 * np.sin(2 * np.pi * 0.15 * t), q=4) * 0.4
    swell = 0.7 + 0.3 * np.sin(2 * np.pi * 0.2 * t)
    return reverb((tone + air) * swell * env_adsr(n, 1.5, 0.0, 1.0, 2.0), rt60=3.0, mix=0.3)


@sound("battement-coeur", "Battement de cœur", "suspense",
       ["coeur", "heartbeat", "stress", "peur", "tension", "battement", "pouls"], level=-14)
def _():
    d = 4.4
    out = np.zeros(int(d * SR))
    for i in range(5):
        at = 0.1 + i * 0.86
        place(out, lp(tom(75, 48, 16, 0.3), 300), at)
        place(out, 0.7 * lp(tom(65, 42, 18, 0.3), 260), at + 0.16)
    return drive(out, 1.3)


@sound("magie", "Étincelles magiques", "suspense",
       ["magie", "magic", "etincelles", "sparkle", "fee", "apparition", "baguette", "revelation"],
       level=-17)
def _():
    d = 2.6
    out = np.zeros(int(d * SR))
    scale = [72, 74, 76, 79, 81, 84, 86, 88, 91, 93, 96, 98]
    rng = np.random.default_rng(130)
    for i, nn in enumerate(scale * 2):
        at = i * 0.055 + rng.uniform(0, 0.02)
        place(out, bell(midi(nn), 1.2, decay=4.5), at, rng.uniform(0.15, 0.35))
    shimmer = hp(white(len(out), 131), 6000) * env_adsr(len(out), 0.6, 0.0, 1.0, 1.5) * 0.04
    return reverb(out + shimmer, rt60=2.0, mix=0.35)


@sound("stinger-horreur", "Cordes d'horreur", "suspense",
       ["horreur", "horror", "peur", "screamer", "violons", "cri", "frayeur", "jumpscare"],
       level=-14)
def _():
    d = 2.0
    n = int(d * SR)
    t = np.arange(n) / SR
    strings = np.zeros(n)
    for f in (1175, 1245, 1319, 1397, 880, 932):
        vib = 1 + 0.008 * np.sin(2 * np.pi * (6 + f % 3) * t)
        strings += saw(f * vib, limit=12_000)
    trem = 0.6 + 0.4 * np.sin(2 * np.pi * 16 * t)
    out = bp(strings, 600, 7000) * trem * env_adsr(n, 0.01, 0.4, 0.5, 1.0) * 0.3
    return reverb(out + 0.6 * fit(kick(1.0), d), rt60=2.0, mix=0.3)


# Interface & jeux ----------------------------------------------------------------

@sound("bip-censure", "Bip de censure", "interface",
       ["bip", "censure", "beep", "gros mot", "insulte", "censored", "bleep"], level=-16)
def _():
    d = 1.0
    return sine(1000, d) * env_adsr(int(d * SR), 0.004, 0.0, 1.0, 0.006)


@sound("notification", "Notification", "interface",
       ["notification", "message", "alerte", "telephone", "ping", "sms"], level=-16)
def _():
    out = np.zeros(int(0.9 * SR))
    place(out, bell(midi(81), 0.6, decay=6, ratios=[(1, 1), (2, 0.2), (3, 0.05)]), 0.0)
    place(out, bell(midi(88), 0.7, decay=5, ratios=[(1, 1), (2, 0.2), (3, 0.05)]), 0.11)
    return reverb(out, rt60=0.5, mix=0.15)


@sound("message-envoye", "Message envoyé", "interface",
       ["envoye", "send", "message", "mail", "swoosh", "sms", "partir"], level=-16)
def _():
    sw = whoosh(0.3, 800, 7000, seed=140, pan_sweep=False, q=1.6)
    out = np.zeros(int(0.5 * SR))
    place(out, sw, 0.0)
    n = int(0.12 * SR)
    place(out, np.sin(phase_of(500 + 1200 * (np.arange(n) / n))) * env_exp(n, 30), 0.25, 0.6)
    return out


@sound("clic-souris", "Clic de souris", "interface",
       ["clic", "click", "souris", "mouse", "bouton", "selection"], level=-19)
def _():
    out = np.zeros(int(0.2 * SR))
    for at, f in ((0.0, 3200), (0.075, 2600)):
        m = int(0.03 * SR)
        place(out, svf(white(m, int(f)) * env_exp(m, 600), f, q=6) * 2, at)
    return out


@sound("clavier", "Frappe au clavier", "interface",
       ["clavier", "keyboard", "taper", "typing", "hacker", "ecrire", "ordinateur"], level=-17)
def _():
    d = 3.0
    out = np.zeros((2, int(d * SR)))
    rng = np.random.default_rng(150)
    at = 0.05
    while at < d - 0.1:
        m = int(0.04 * SR)
        f = rng.uniform(1800, 4200)
        key = svf(white(m, int(rng.integers(1 << 30))) * env_exp(m, 400), f, q=4) * 2
        key += 0.4 * lp(white(m), 600) * env_exp(m, 120)
        out[:, int(at * SR): int(at * SR) + m] += stereo(key, rng.uniform(-0.4, 0.4))[:, : out.shape[1] - int(at * SR)]
        at += rng.uniform(0.07, 0.2) + (0.35 if rng.random() < 0.08 else 0)
    return out


@sound("compte-a-rebours", "Compte à rebours (3, 2, 1)", "interface",
       ["compte a rebours", "countdown", "depart", "bip", "3 2 1", "go", "course"], level=-17)
def _():
    out = np.zeros(int(3.9 * SR))
    for i in range(3):
        place(out, sine(880, 0.16) * env_adsr(int(0.16 * SR), 0.003, 0.0, 1.0, 0.02), i * 1.0)
    place(out, sine(1760, 0.7) * env_adsr(int(0.7 * SR), 0.003, 0.0, 1.0, 0.08), 3.0)
    return out


@sound("erreur", "Erreur", "interface",
       ["erreur", "error", "alerte", "probleme", "attention", "refus", "non"], level=-16)
def _():
    out = np.zeros(int(0.6 * SR))
    for at, nn in ((0.0, 76), (0.16, 69)):
        tone = lp(square(midi(nn), 0.22, 8000), 3000)
        place(out, tone * env_adsr(int(0.22 * SR), 0.004, 0.05, 0.6, 0.05) * 0.6, at)
    return out


@sound("piece-8bit", "Pièce (8-bit)", "interface",
       ["piece", "coin", "8-bit", "jeu video", "retro", "bonus", "argent", "arcade"], level=-16)
def _():
    out = np.zeros(int(0.6 * SR))
    place(out, chip(midi(84), 0.07), 0.0)
    place(out, chip(midi(91), 0.45, decay=7), 0.07)
    return out


@sound("saut-8bit", "Saut (8-bit)", "interface",
       ["saut", "jump", "8-bit", "jeu video", "retro", "arcade", "sauter"], level=-16)
def _():
    d = 0.22
    n = int(d * SR)
    t = np.arange(n) / SR
    return square(260 * (4.0 ** (t / d)), None, 14_000) * env_adsr(n, 0.002, 0.0, 1.0, 0.03)


@sound("game-over-8bit", "Game over (8-bit)", "interface",
       ["game over", "perdu", "8-bit", "jeu video", "retro", "fin", "mort", "echec"], level=-16)
def _():
    out = np.zeros(int(2.0 * SR))
    for i, nn in enumerate((71, 70, 69, 68)):
        place(out, chip(midi(nn), 0.24), i * 0.26)
    n = int(0.9 * SR)
    t = np.arange(n) / SR
    last = square(midi(56) * (1 + 0.02 * np.sin(2 * np.pi * 7 * t)), None, 12_000)
    place(out, last * env_adsr(n, 0.004, 0.0, 1.0, 0.3), 1.04)
    return out


@sound("bonus-8bit", "Bonus (8-bit)", "interface",
       ["power up", "bonus", "8-bit", "niveau", "level up", "jeu video", "retro", "amelioration"],
       level=-16)
def _():
    out = np.zeros(int(1.0 * SR))
    notes = [60, 64, 67, 72, 76, 79, 84, 88]
    for i, nn in enumerate(notes):
        place(out, chip(midi(nn), 0.06), i * 0.055)
    place(out, chip(midi(91), 0.4, decay=6), len(notes) * 0.055)
    return out


@sound("declic-photo", "Déclic photo", "interface",
       ["photo", "appareil", "camera", "shutter", "declic", "capture", "flash"], level=-16)
def _():
    out = np.zeros(int(0.45 * SR))
    for at, f in ((0.0, 2500), (0.09, 1800)):
        m = int(0.05 * SR)
        place(out, svf(white(m, int(f) + 3) * env_exp(m, 250), f, q=3) * 2, at)
    place(out, 0.15 * bp(white(int(0.1 * SR), 160), 3000, 9000) * env_exp(int(0.1 * SR), 30), 0.01)
    return out


# Ambiances -----------------------------------------------------------------------

@sound("vent", "Vent", "ambiances", ["vent", "wind", "tempete", "desert", "froid", "souffle"],
       level=-20)
def _():
    d = 8.0
    n = int(d * SR)
    t = np.arange(n) / SR
    out = []
    for ch in range(2):
        gust = 0.55 + 0.45 * np.sin(2 * np.pi * 0.13 * t + ch) * np.sin(2 * np.pi * 0.07 * t + 1.3)
        cutoff = 350 + 600 * gust
        out.append(svf(colored(n, 1.2, 170 + ch), cutoff, q=1.8) * gust)
    return np.stack(out) * env_adsr(n, 1.0, 0.0, 1.0, 1.5)


@sound("pluie", "Pluie", "ambiances", ["pluie", "rain", "orage", "eau", "gouttes", "averse"],
       level=-20)
def _():
    d = 8.0
    n = int(d * SR)
    base = np.stack([lp(hp(colored(n, 0.6, 180 + ch), 600), 9000) * 0.5 for ch in range(2)])
    drops = np.zeros((2, n))
    rng = np.random.default_rng(182)
    for _ in range(900):
        at = int(rng.uniform(0, d - 0.02) * SR)
        m = int(0.008 * SR)
        drop = svf(white(m, int(rng.integers(1 << 30))) * env_exp(m, 900), rng.uniform(2500, 7000), q=3)
        drops[:, at:at + m] += stereo(drop * rng.uniform(0.2, 0.8), rng.uniform(-0.9, 0.9))
    return (base + drops) * env_adsr(n, 0.8, 0.0, 1.0, 1.2)


@sound("neige-tele", "Neige de télé", "ambiances",
       ["static", "tele", "television", "neige", "parasites", "bruit blanc", "signal", "vhs"],
       level=-22)
def _():
    d = 3.0
    n = int(d * SR)
    noise = lp(white(n, 190), 11_000)
    hum = 0.05 * (sine(50, d) + 0.5 * sine(150, d))
    return (noise + hum) * env_adsr(n, 0.02, 0.0, 1.0, 0.1)


# -- rendu -----------------------------------------------------------------------

def loudness_gain(x: np.ndarray, target_db: float) -> float:
    s = as_stereo(x).mean(axis=0)
    win = int(0.3 * SR)
    if len(s) < win:
        rms = math.sqrt(float(np.mean(s ** 2)) + 1e-12)
    else:
        sq = np.convolve(s ** 2, np.ones(win) / win, mode="valid")
        rms = math.sqrt(float(np.max(sq)) + 1e-12)
    return 10 ** (target_db / 20) / rms


def finish(x: np.ndarray, level: float) -> np.ndarray:
    s = trim_tail(as_stereo(np.nan_to_num(x)))
    s = s - np.mean(s, axis=1, keepdims=True) * 0  # pas de décalage : les sons sont déjà centrés
    s = s * loudness_gain(s, level)
    peak = float(np.max(np.abs(s)))
    if peak > 0.891:   # -1 dBFS
        s *= 0.891 / peak
    fade = min(s.shape[1] // 4, int(0.004 * SR))
    if fade:
        s[:, :fade] *= np.linspace(0, 1, fade)
        s[:, -fade:] *= np.linspace(1, 0, fade)
    return s


def peaks(x: np.ndarray, count: int = 48) -> list[int]:
    level = np.max(np.abs(as_stereo(x)), axis=0)
    chunks = np.array_split(level, count)
    values = np.array([float(np.max(c)) if len(c) else 0.0 for c in chunks])
    top = float(np.max(values)) or 1.0
    return [int(round(100 * v / top)) for v in values]


def _encode(path: Path, data: np.ndarray) -> None:
    pcm = (np.clip(data.T, -1, 1) * 32767).astype("<i2")
    with tempfile.NamedTemporaryFile(suffix=".raw", delete=False) as tmp:
        tmp.write(pcm.tobytes())
        raw = tmp.name
    try:
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "s16le", "-ar", str(SR),
             "-ac", "2", "-i", raw, "-c:a", "libvorbis", "-q:a", "5",
             "-metadata", "artist=Cuvio", "-metadata", "copyright=CC0 1.0",
             "-metadata", f"title={path.stem}", str(path)],
            check=True,
        )
    finally:
        Path(raw).unlink(missing_ok=True)


def decoded_peak(path: Path) -> float:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "f32le", "-"],
                         capture_output=True, check=True).stdout
    x = np.frombuffer(raw, np.float32)
    return float(np.max(np.abs(x))) if len(x) else 0.0


def write_ogg(path: Path, data: np.ndarray) -> float:
    """Vorbis dépasse un peu les crêtes des sons percussifs : on vérifie le
    fichier décodé et on réencode plus bas si besoin (crête ≤ -0,5 dBFS)."""

    for _ in range(4):
        _encode(path, data)
        peak = decoded_peak(path)
        if peak <= 0.944:
            return peak
        data = data * (0.9 / peak)
    return peak


CATEGORIES = {   # V0.17.3 : plus de catégorie « synthèse » ni de préfixe « Mèmes › »
    "impacts": "Impacts & explosions",
    "transitions": "Transitions",
    "bruitages": "Bruitages",
    "reactions": "Réactions",
    "memes": "Mèmes",
    "voix": "Voix",
    "jeux": "Jeux vidéo & applis",
    "interface": "Interface & clics",
    "suspense": "Suspense & musiques",
    "jingles": "Jingles",
}

# Anciennes catégories des sons de synthèse : gardées comme étiquettes.
SYNTH_LABELS = {
    "memes": "meme comique", "reactions": "reaction", "transitions": "transition",
    "impacts": "impact", "suspense": "suspense drame", "interface": "interface",
    "ambiances": "ambiance",
}
# V0.17.3 : chaque son de synthèse retourne dans sa catégorie (whoosh → Transitions).
SYNTH_CATEGORY = {"memes": "memes", "reactions": "reactions", "transitions": "transitions", "impacts": "impacts", "suspense": "suspense", "interface": "interface", "ambiances": "bruitages"}
# V0.17.1 : sons de synthèse remplacés par de vrais sons Kenney.
SYNTH_REPLACED = {"clic-souris", "erreur", "piece-8bit", "saut-8bit", "game-over-8bit",
                  "bonus-8bit", "coup-de-poing", "choc", "chute", "laser", "explosion"}


def trim_head(x: np.ndarray, floor_db: float = -55.0, keep: float = 0.004) -> np.ndarray:
    s = as_stereo(x)
    level = np.max(np.abs(s), axis=0)
    limit = np.max(level) * 10 ** (floor_db / 20)
    idx = np.nonzero(level > limit)[0]
    if not len(idx):
        return s
    return s[:, max(0, idx[0] - int(keep * SR)):]


def main(argv: list[str] | None = None) -> int:
    argv = list(argv or [])
    kenney_root = None
    if "--kenney" in argv:
        at = argv.index("--kenney")
        kenney_root = Path(argv[at + 1])
        del argv[at:at + 2]
    only = argv or None
    OUT.mkdir(parents=True, exist_ok=True)
    entries = []
    if kenney_root is not None:
        sys.path.insert(0, str(Path(__file__).parent))
        from generer_pack_kenney import decode, kenney_items

        for item in kenney_items(kenney_root):
            key = item["key"]
            target = OUT / f"{key}.ogg"
            data = finish(trim_head(decode(item["source"])), item["level"])
            if not only or key in only:
                write_ogg(target, data)
            entries.append({
                "key": key, "title": item["title"], "category": item["category"],
                "tags": item["tags"], "source": "Kenney (kenney.nl), CC0",
                "duration_us": int(round(data.shape[1] / SR * 1_000_000)),
                "file": target.name, "peaks": peaks(data),
            })
        print(f"{len(entries)} sons Kenney")
    for item in SOUNDS:
        key = item["key"]
        if key in SYNTH_REPLACED:
            continue
        target = OUT / f"{key}.ogg"
        data = finish(item["make"](), item["level"])
        if not only or key in only:
            write_ogg(target, data)
        entries.append({
            "key": key,
            "title": item["title"],
            "category": SYNTH_CATEGORY.get(item["category"], "bruitages"),
            "tags": [*item["tags"], SYNTH_LABELS.get(item["category"], ""), "synthese"],
            "source": "Cuvio, CC0",
            "duration_us": int(round(data.shape[1] / SR * 1_000_000)),
            "file": target.name,
            "peaks": peaks(data),
        })
    # Les mèmes (ajouter_memes_pack.py) sont conservés tels quels.
    previous = OUT / "catalogue.json"
    kept_categories = {}
    if previous.is_file():
        old = json.loads(previous.read_text(encoding="utf-8"))
        memes = [e for e in old["sounds"] if e["source"] == "Mèmes courants du web"]
        entries.extend(memes)
        kept_categories = {}
    used = {entry["file"] for entry in entries}
    for old in OUT.glob("*.ogg"):
        if old.name not in used:
            old.unlink()
    catalogue = {
        "version": PACK_VERSION,
        "license": "CC0 1.0 — sons Kenney (kenney.nl) et sons créés par Cuvio, libres sans crédit ; "
                   "mèmes courants du web (voir LICENCE.txt).",
        "categories": {**CATEGORIES, **kept_categories},
        "sounds": entries,
    }
    (OUT / "catalogue.json").write_text(json.dumps(catalogue, ensure_ascii=False, indent=1),
                                        encoding="utf-8")
    print(f"{len(entries)} sons")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
