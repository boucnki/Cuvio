"""Bruitages fabriqués par Cuvio (V0.10.0).

Les sons des effets combinés sont synthétisés localement par FFmpeg (aucun
fichier tiers, aucun droit à gérer, hors ligne). Ils sont créés une seule fois
dans le cache, en WAV 48 kHz stéréo, puis importés comme des médias normaux.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from cuvio.infrastructure.ffmpeg_tools import HIDDEN_PROCESS_FLAGS, FFmpegTools

# Version des recettes : changer ce numéro régénère les sons.
SFX_VERSION = 2


@dataclass(frozen=True)
class SoundRecipe:
    key: str
    label: str
    duration: float
    source: str  # source lavfi (expression)
    filters: str  # filtres audio appliqués ensuite


SOUNDS: dict[str, SoundRecipe] = {
    item.key: item
    for item in (
        SoundRecipe(
            "boom", "Boom grave", 1.6,
            "aevalsrc='0.9*sin(2*PI*(38*t+90*(1-exp(-t*9))/9))*exp(-t*3.2)"
            "+0.25*(random(0)*2-1)*exp(-t*22)':s=48000:d=1.6",
            "lowpass=f=900,afade=t=out:st=1.2:d=0.4",
        ),
        SoundRecipe(
            "grondement", "Grondement", 2.6,
            "anoisesrc=d=2.6:c=brown:r=48000:a=0.9:seed=7",
            "lowpass=f=140,lowpass=f=140,volume=3.5,"
            "afade=t=in:d=0.08,afade=t=out:st=1.1:d=1.5",
        ),
        SoundRecipe(
            "whoosh", "Whoosh", 0.9,
            "anoisesrc=d=0.9:c=pink:r=48000:a=0.8:seed=3",
            "highpass=f=300,lowpass=f=4000,volume='pow(sin(PI*t/0.9),3)*3.5':eval=frame",
        ),
        SoundRecipe(
            "declic", "Déclic photo", 0.35,
            "aevalsrc='(random(0)*2-1)*(exp(-t*90)+0.8*exp(-(t-0.085)*70)*gte(t,0.085))':"
            "s=48000:d=0.35",
            "highpass=f=1200,volume=1.2",
        ),
        SoundRecipe(
            "choc", "Choc", 0.8,
            "aevalsrc='0.8*sin(2*PI*55*t)*exp(-t*7)+0.6*(random(0)*2-1)*exp(-t*30)':"
            "s=48000:d=0.8",
            "lowpass=f=2500",
        ),
        SoundRecipe(
            # V0.10.1 : trois accords cuivrés dramatiques (0 s, 0,45 s, 0,9 s).
            "dun_dun_dun", "Dun dun DUN", 1.9,
            "aevalsrc='0.62*(gte(t,0)*(1-exp(-(t-0)*70))*exp(-(t-0)*5.5)*(0.7*sin(2*PI*73.42*t)+1*sin(2*PI*146.83*t)+0.55*sin(2*PI*293.66*t)+0.35*sin(2*PI*440.49*t)+0.22*sin(2*PI*587.32*t)+0.12*sin(2*PI*734.15*t))+gte(t,0.45)*(1-exp(-(t-0.45)*70))*exp(-(t-0.45)*5.5)*(0.7*sin(2*PI*69.30*t)+1*sin(2*PI*138.59*t)+0.55*sin(2*PI*277.18*t)+0.35*sin(2*PI*415.77*t)+0.22*sin(2*PI*554.36*t)+0.12*sin(2*PI*692.95*t))+gte(t,0.9)*(1-exp(-(t-0.9)*70))*exp(-(t-0.9)*3.2)*(0.7*sin(2*PI*55.00*t)+1*sin(2*PI*110.00*t)+0.55*sin(2*PI*220.00*t)+0.35*sin(2*PI*330.00*t)+0.22*sin(2*PI*440.00*t)+0.12*sin(2*PI*550.00*t)))':s=48000:d=1.9",
            "lowpass=f=2600,aecho=0.9:0.9:60:0.25,afade=t=out:st=1.45:d=0.45",
        ),
        SoundRecipe(
            # V0.10.3 : deux criquets qui stridulent par salves.
            "criquets", "Criquets", 3.2,
            "aevalsrc='0.22*sin(2*PI*4400*t)*pow(0.5+0.5*sin(2*PI*30*t),3)"
            "*lt(mod(t,0.75),0.22)"
            "+0.15*sin(2*PI*4900*t)*pow(0.5+0.5*sin(2*PI*34*t),3)"
            "*lt(mod(t+0.37,0.9),0.18)':s=48000:d=3.2",
            "highpass=f=2500,afade=t=in:d=0.15,afade=t=out:st=2.7:d=0.5,volume=2.2",
        ),
        SoundRecipe(
            # V0.10.3 : disque rayé (aller-retour de platine).
            "scratch", "Disque rayé", 0.75,
            "aevalsrc='0.5*sin(2*PI*(380*t-160*cos(2*PI*5.5*t)/(2*PI*5.5)))"
            "*exp(-t*2.5)+0.35*(random(0)*2-1)*(0.5+0.5*sin(2*PI*11*t))*exp(-t*3)'"
            ":s=48000:d=0.75",
            "bandpass=f=1400:width_type=h:w=1800,volume=1.6,afade=t=out:st=0.55:d=0.2",
        ),
        SoundRecipe(
            # V0.10.4 : bip de censure (1 kHz), coupé à la durée voulue.
            "bip", "Bip de censure", 6.0,
            "sine=f=1000:sample_rate=48000:d=6",
            "volume=0.45,afade=t=in:d=0.006",
        ),
        SoundRecipe(
            # V0.10.5 : bulles (petits « bloup » qui montent).
            "bulles", "Bulles", 1.8,
            "aevalsrc='1.4*(gte(t,0.05)*sin(2*PI*(520*(t-0.05)+1560*pow(t-0.05,2)))*exp(-(t-0.05)*28)+gte(t,0.22)*sin(2*PI*(700*(t-0.22)+2100*pow(t-0.22,2)))*exp(-(t-0.22)*28)+gte(t,0.31)*sin(2*PI*(430*(t-0.31)+1290*pow(t-0.31,2)))*exp(-(t-0.31)*28)+gte(t,0.55)*sin(2*PI*(820*(t-0.55)+2460*pow(t-0.55,2)))*exp(-(t-0.55)*28)+gte(t,0.68)*sin(2*PI*(600*(t-0.68)+1800*pow(t-0.68,2)))*exp(-(t-0.68)*28)+gte(t,0.9)*sin(2*PI*(480*(t-0.9)+1440*pow(t-0.9,2)))*exp(-(t-0.9)*28)+gte(t,1.05)*sin(2*PI*(900*(t-1.05)+2700*pow(t-1.05,2)))*exp(-(t-1.05)*28)+gte(t,1.3)*sin(2*PI*(650*(t-1.3)+1950*pow(t-1.3,2)))*exp(-(t-1.3)*28))':s=48000:d=1.8",
            "lowpass=f=2500,aecho=0.8:0.5:30:0.3,afade=t=out:st=1.4:d=0.4",
        ),
        SoundRecipe(
            # V0.10.10 : bande qui se rembobine (aigu qui ondule + cliquetis).
            "rembobinage", "Rembobinage", 1.2,
            "aevalsrc='0.32*sin(2*PI*(1100*t+900*t*t+260*sin(2*PI*13*t)/(2*PI*13)))"
            "+0.22*sin(2*PI*(1650*t+1350*t*t+390*sin(2*PI*13*t)/(2*PI*13)))"
            "+0.18*(random(0)*2-1)*(0.5+0.5*sin(2*PI*47*t))':s=48000:d=1.2",
            "highpass=f=500,lowpass=f=6000,afade=t=in:d=0.06,afade=t=out:st=1.0:d=0.2,"
            "volume=1.4",
        ),
        SoundRecipe(
            "glitch", "Glitch numérique", 0.6,
            "aevalsrc='0.45*sgn(sin(2*PI*(180+600*mod(floor(t*14),5))*t))*lt(mod(t,0.09),0.05)':"
            "s=48000:d=0.6",
            "acrusher=bits=6:mode=lin,afade=t=out:st=0.45:d=0.15",
        ),
    )
}


def sfx_folder() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) if base else Path.home() / ".cuvio"
    return root / "Cuvio" / "Sons"


def sound_path(key: str, tools: FFmpegTools | None = None) -> Path:
    """Chemin du son (créé au besoin). Lève RuntimeError si FFmpeg échoue."""

    recipe = SOUNDS[key]
    folder = sfx_folder()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"cuvio-{recipe.key}-v{SFX_VERSION}.wav"
    if target.is_file() and target.stat().st_size > 1_000:
        return target
    ffmpeg = (tools or FFmpegTools.locate()).ffmpeg
    if not ffmpeg:
        raise RuntimeError("FFmpeg est introuvable : impossible de créer le bruitage.")
    temporary = target.with_suffix(".tmp.wav")
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", recipe.source,
        "-af", recipe.filters + ",aformat=sample_fmts=s16:channel_layouts=stereo,"
        "alimiter=limit=0.89",
        "-ar", "48000", "-ac", "2", "-t", f"{recipe.duration:.3f}",
        str(temporary),
    ]
    result = subprocess.run(
        command, capture_output=True, creationflags=HIDDEN_PROCESS_FLAGS, timeout=30
    )
    if result.returncode != 0 or not temporary.is_file():
        temporary.unlink(missing_ok=True)
        raise RuntimeError(
            "Le bruitage n’a pas pu être créé : "
            + result.stderr.decode("utf-8", "replace")[-300:]
        )
    os.replace(temporary, target)
    return target


__all__ = ["SOUNDS", "SoundRecipe", "sfx_folder", "sound_path"]
