"""Effets combinés : image + mouvement + son en un clic (V0.10.0, V0.10.1).

Une recette ne crée rien de caché : elle pose de vraies images-clés (zoom,
rotation, intensités d'effets), ajoute des effets dans la pile du clip et
dépose un bruitage sur une piste audio. Tout reste modifiable ensuite, et
l'ensemble s'annule d'un seul Ctrl+Z.

Moments d'un point (``CurvePoint.at``), relatifs au point d'application (la
tête de lecture) :
- ``avant`` : une image avant (départ net d'un saut) ;
- ``debut`` / ``fin`` : début et fin de l'effet (durée réglable) ;
- ``retour`` : ``fin`` + ``release_us`` (retour à la normale) ;
- ``+0.45`` : secondes après le début (calé sur un son, par exemple) ;
- ``p0.3`` : fraction de la durée (suit le réglage de durée) ;
- ``fin-0.4`` : secondes avant (ou ``fin+0.2`` après) la fin.
"""

from __future__ import annotations

from dataclasses import dataclass, field

INTENSITY_FACTORS = {"leger": 0.6, "normal": 1.0, "fort": 1.5}
INTENSITY_LABELS = {"leger": "Léger", "normal": "Normal", "fort": "Fort"}


@dataclass(frozen=True)
class CurvePoint:
    at: str
    value: float  # zoom : facteur de l'échelle actuelle ; rotation : degrés
    #               ajoutés ; effet : intensité 0..100 (× intensité choisie)
    interpolation: str = "smooth"


@dataclass(frozen=True)
class EffectCurve:
    kind: str
    points: tuple[CurvePoint, ...] = ()
    # Intensité fixe (sans images-clés) quand ``points`` est vide.
    amount: float = 100.0


@dataclass(frozen=True)
class Recipe:
    key: str
    label: str
    family: str
    description: str
    default_duration_us: int
    zoom: tuple[CurvePoint, ...] = ()
    rotation: tuple[CurvePoint, ...] = ()
    effects: tuple[EffectCurve, ...] = ()
    sound: str = ""
    release_us: int = 250_000
    # Moment où démarre le bruitage (V0.10.2), ex. « fin-0.4 ».
    sound_at: str = "debut"
    # Photo souvenir : l'effet s'applique sur un arrêt sur image inséré.
    freeze: bool = False
    # V0.10.2 : le zoom est posé sur chaque temps fort détecté dans le son.
    beats: bool = False
    # V0.10.3 : « pulse » (le motif rejoué sur chaque temps) ou « alterne »
    # (plan serré un temps sur deux).
    beat_pattern: str = "pulse"
    # V0.10.4 — déplacement (fraction de la largeur / hauteur du projet,
    # ajouté à la position actuelle).
    pan_x: tuple[CurvePoint, ...] = ()
    pan_y: tuple[CurvePoint, ...] = ()
    # Toujours sur le clip entier (Ken Burns).
    whole_clip: bool = False
    # V0.10.5 : effet d'ambiance, posé sur tout le clip sélectionné (ou
    # sous la tête de lecture) au lieu de démarrer à la tête de lecture.
    durable: bool = False
    # D'un clip à l'autre : sens du déplacement et du zoom alternés.
    alternate_direction: bool = False
    # Zoom vers le visage détecté sous la tête de lecture.
    face_anchor: bool = False
    # Censure : son du clip coupé, bruitage à la durée exacte, zone du
    # visage pixellisée.
    censor: bool = False
    tags: tuple[str, ...] = field(default_factory=tuple)


FAMILIES: dict[str, str] = {
    "punch": "Punch",
    "zoom": "Zooms",
    "rythme": "Rythme",
    "ambiance": "Ambiance",
    "humour": "Humour",
    "pro": "Pro",
}


def _p(at: str, value: float, interpolation: str = "smooth") -> CurvePoint:
    return CurvePoint(at, value, interpolation)


RECIPES: dict[str, Recipe] = {
    recipe.key: recipe
    for recipe in (
        # -- Punch -----------------------------------------------------------
        Recipe(
            key="moment_de_verite",
            label="Moment de vérité",
            family="punch",
            description=(
                "L'image saute en plan serré, passe en noir et blanc avec une "
                "vignette, puis dézoome lentement. Boom grave au moment du saut."
            ),
            default_duration_us=2_000_000,
            zoom=(_p("avant", 1.0, "linear"), _p("debut", 1.18, "ease_out:70"),
                  _p("fin", 1.0)),
            effects=(
                EffectCurve("noir_blanc", (
                    _p("avant", 0.0, "linear"), _p("debut", 100.0, "linear"),
                    _p("fin", 100.0), _p("retour", 0.0),
                )),
                EffectCurve("vignette", (
                    _p("avant", 0.0, "linear"), _p("debut", 55.0, "linear"),
                    _p("fin", 55.0), _p("retour", 0.0),
                )),
            ),
            sound="boom",
        ),
        Recipe(
            key="punch_in",
            label="Punch-in",
            family="punch",
            description=(
                "Zoom avant éclair (0,15 s) pour souligner une phrase, maintenu "
                "pendant la durée puis relâché. Whoosh."
            ),
            default_duration_us=1_500_000,
            zoom=(_p("debut", 1.0, "ease_out:80"), _p("+0.15", 1.25, "linear"),
                  _p("fin", 1.25, "ease_in:40"), _p("retour", 1.0)),
            sound="whoosh",
            release_us=150_000,
        ),
        Recipe(
            key="impact",
            label="Impact",
            family="punch",
            description=(
                "Choc : flash blanc, secousse et coup de zoom qui retombent "
                "aussitôt. Idéal sur une chute, un coup, une révélation."
            ),
            default_duration_us=600_000,
            zoom=(_p("avant", 1.0, "linear"), _p("debut", 1.2, "ease_out:60"),
                  _p("fin", 1.0)),
            effects=(
                EffectCurve("flash", (
                    _p("avant", 0.0, "linear"), _p("debut", 75.0, "ease_out:50"),
                    _p("p0.3", 0.0, "linear"),
                )),
                EffectCurve("tremblement", (
                    _p("avant", 0.0, "linear"), _p("debut", 100.0, "ease_out:40"),
                    _p("fin", 0.0, "linear"),
                )),
            ),
            sound="choc",
        ),
        # V0.17.3 : effets « mèmes » simples, à poser avec un son de l'onglet Sons.
        Recipe(
            key="secousse",
            label="Secousse",
            family="punch",
            description=(
                "L'image tremble fort puis se calme. Sur un choc, un cri, un "
                "vine boom."
            ),
            default_duration_us=700_000,
            effects=(
                EffectCurve("tremblement", (
                    _p("avant", 0.0, "linear"), _p("debut", 100.0, "ease_out:50"),
                    _p("fin", 0.0, "linear"),
                )),
            ),
            sound="choc",
            release_us=120_000,
            tags=("meme", "shake", "tremblement"),
        ),
        Recipe(
            key="flash_blanc",
            label="Flash",
            family="punch",
            description="Éclair blanc qui s'efface aussitôt. Sur une révélation ou une photo.",
            default_duration_us=450_000,
            effects=(
                EffectCurve("flash", (
                    _p("avant", 0.0, "linear"), _p("debut", 90.0, "ease_out:60"),
                    _p("fin", 0.0, "linear"),
                )),
            ),
            sound="declic",
            release_us=80_000,
            tags=("meme", "flash", "eclair"),
        ),
        Recipe(
            key="zoom_dramatique",
            label="Zoom dramatique",
            family="punch",
            description=(
                "Zoom éclair et très serré sur le visage, bords assombris, "
                "tenu le temps du son : le regard dramatique des mèmes."
            ),
            default_duration_us=1_600_000,
            effects=(
                EffectCurve("zoom_point", (
                    _p("debut", 0.0, "ease_out:85"), _p("+0.12", 100.0, "linear"),
                    _p("fin", 100.0, "ease_in:40"), _p("retour", 0.0),
                )),
                EffectCurve("vignette", (
                    _p("debut", 0.0, "linear"), _p("+0.12", 60.0, "linear"),
                    _p("fin", 60.0), _p("retour", 0.0),
                )),
            ),
            face_anchor=True,
            sound="boom",
            release_us=200_000,
            tags=("meme", "dramatic", "zoom"),
        ),
        Recipe(
            key="dun_dun_dun",
            label="Dun dun DUN",
            family="punch",
            description=(
                "Trois coups de zoom de plus en plus serrés, calés sur trois "
                "notes dramatiques, et l'image s'assombrit sur les bords."
            ),
            default_duration_us=2_400_000,
            zoom=(_p("avant", 1.0, "hold"), _p("debut", 1.12, "hold"),
                  _p("+0.45", 1.26, "hold"), _p("+0.9", 1.45, "linear"),
                  _p("fin", 1.45), _p("retour", 1.0)),
            effects=(
                EffectCurve("vignette", (
                    _p("avant", 0.0, "hold"), _p("debut", 30.0, "hold"),
                    _p("+0.45", 55.0, "hold"), _p("+0.9", 80.0, "linear"),
                    _p("fin", 80.0), _p("retour", 0.0),
                )),
            ),
            sound="dun_dun_dun",
            release_us=300_000,
        ),
        Recipe(
            key="photo_souvenir",
            label="Photo souvenir",
            family="punch",
            description=(
                "Clic d'appareil photo : flash, l'image se fige en photo papier "
                "légèrement penchée, puis la vidéo reprend. Insère un arrêt sur "
                "image de la durée choisie."
            ),
            default_duration_us=1_800_000,
            zoom=(_p("debut", 0.9, "linear"), _p("fin", 0.86, "linear")),
            rotation=(_p("debut", -3.0, "ease_out:60"), _p("p0.25", -4.0, "linear"),
                      _p("fin", -4.0, "linear")),
            effects=(
                EffectCurve("cadre_photo", amount=100.0),
                EffectCurve("sepia", amount=35.0),
                EffectCurve("flash", (
                    _p("debut", 100.0, "ease_out:50"), _p("p0.18", 0.0, "linear"),
                )),
            ),
            sound="declic",
            freeze=True,
        ),
        # -- Zooms -----------------------------------------------------------
        Recipe(
            key="zoom_progressif",
            label="Zoom progressif",
            family="zoom",
            description=(
                "Rapprochement lent et régulier, pour la tension ou l'émotion. "
                "Le plan reste ensuite serré jusqu'à la fin du clip."
            ),
            default_duration_us=3_000_000,
            zoom=(_p("debut", 1.0, "ease_in_out:30"), _p("fin", 1.15, "linear")),
        ),
        Recipe(
            key="zoom_brutal",
            label="Zoom brutal",
            family="zoom",
            description=(
                "Saut instantané en plan serré, puis retour net à la fin de la "
                "durée : le « jump zoom » des vlogs."
            ),
            default_duration_us=1_200_000,
            zoom=(_p("avant", 1.0, "hold"), _p("debut", 1.35, "hold"),
                  _p("fin", 1.0, "hold")),
        ),
        Recipe(
            key="dezoom",
            label="Dézoom révélation",
            family="zoom",
            description=(
                "L'image se rapproche lentement… puis dézoome d'un coup à la fin "
                "pour révéler toute la scène. Whoosh au moment du dézoom."
            ),
            default_duration_us=2_000_000,
            zoom=(_p("debut", 1.0, "ease_in:40"), _p("fin", 1.35, "hold"),
                  _p("retour", 1.0, "linear")),
            sound="whoosh",
            sound_at="fin-0.4",
            release_us=33_000,
        ),
        Recipe(
            key="zoom_battement",
            label="Battement",
            family="zoom",
            description=(
                "Petite pulsation : l'image grossit d'un coup puis revient en "
                "douceur. Parfait sur un temps fort de musique."
            ),
            default_duration_us=400_000,
            zoom=(_p("avant", 1.0, "linear"), _p("debut", 1.1, "ease_out:50"),
                  _p("fin", 1.0, "linear")),
        ),
        Recipe(
            key="zoom_rebond",
            label="Zoom rebond",
            family="zoom",
            description=(
                "Zoom avant rapide qui dépasse sa cible puis rebondit avant de "
                "se poser : effet élastique et dynamique."
            ),
            default_duration_us=900_000,
            zoom=(_p("debut", 1.0, "ease_out:70"), _p("p0.35", 1.32),
                  _p("p0.65", 1.2), _p("fin", 1.24, "linear")),
        ),
        Recipe(
            key="zoom_detail",
            label="Zoom sur un détail",
            family="zoom",
            description=(
                "Zoom avant en douceur, pause sur le détail, puis retour au "
                "plan d'origine."
            ),
            default_duration_us=2_500_000,
            zoom=(_p("debut", 1.0, "ease_in_out"), _p("p0.3", 1.3, "hold"),
                  _p("p0.7", 1.3, "ease_in_out"), _p("fin", 1.0, "linear")),
        ),
        # -- Rythme (V0.10.2) ------------------------------------------------
        Recipe(
            key="battements_musique",
            durable=True,
            label="Zoom sur les temps",
            family="rythme",
            description=(
                "Trouve le tempo de la musique et fait pulser l'image sur chaque "
                "temps. Musique utilisée : celle que vous avez sélectionnée avec "
                "le clip (Ctrl+clic), sinon la piste audio qui couvre le plus la "
                "plage, sinon le son du clip."
            ),
            default_duration_us=8_000_000,
            zoom=(_p("avant", 1.0, "linear"), _p("debut", 1.12, "ease_out:50"),
                  _p("+0.22", 1.0, "linear")),
            beats=True,
        ),
        Recipe(
            key="alterne_temps",
            durable=True,
            label="Alterné sur les temps",
            family="rythme",
            description=(
                "Plan large, plan serré, plan large… en saut net sur chaque temps "
                "de la musique : l'effet « coupe sur le beat » sans couper. Même "
                "choix de musique que « Zoom sur les temps »."
            ),
            default_duration_us=8_000_000,
            zoom=(_p("debut", 1.15, "hold"),),
            beats=True,
            beat_pattern="alterne",
        ),
        Recipe(
            key="glitch",
            label="Glitch",
            family="rythme",
            description=(
                "Bug numérique : couleurs décalées, gros pixels et image qui saute "
                "par à-coups, avec un grésillement."
            ),
            default_duration_us=600_000,
            zoom=(_p("avant", 1.0, "hold"), _p("debut", 1.05, "hold"),
                  _p("p0.3", 1.0, "hold"), _p("p0.5", 1.08, "hold"),
                  _p("p0.75", 1.02, "hold"), _p("fin", 1.0, "hold")),
            effects=(
                EffectCurve("decalage_rvb", (
                    _p("avant", 0.0, "hold"), _p("debut", 100.0, "hold"),
                    _p("p0.2", 30.0, "hold"), _p("p0.45", 100.0, "hold"),
                    _p("p0.7", 60.0, "hold"), _p("fin", 0.0, "hold"),
                )),
                EffectCurve("pixels", (
                    _p("avant", 0.0, "hold"), _p("p0.15", 70.0, "hold"),
                    _p("p0.3", 0.0, "hold"), _p("p0.6", 50.0, "hold"),
                    _p("p0.72", 0.0, "hold"),
                )),
                EffectCurve("tremblement", (
                    _p("avant", 0.0, "linear"), _p("debut", 70.0, "linear"),
                    _p("fin", 0.0, "linear"),
                )),
            ),
            sound="glitch",
        ),
        Recipe(
            key="stroboscope",
            label="Stroboscope",
            family="rythme",
            description=(
                "Flashs blancs rapides (environ 7 par seconde) : boîte de nuit, "
                "montée de musique, moment de folie."
            ),
            default_duration_us=1_200_000,
            effects=(
                EffectCurve("flash", tuple(
                    [_p("avant", 0.0, "hold")]
                    + [_p(f"p{k / 16:.4f}", 85.0 if k % 2 == 0 else 0.0, "hold")
                       for k in range(16)]
                    + [_p("fin", 0.0, "hold")]
                )),
            ),
        ),
        # -- Ambiance (V0.10.3) ----------------------------------------------
        Recipe(
            key="vhs",
            durable=True,
            label="VHS",
            family="ambiance",
            description=(
                "Vieille cassette vidéo : couleurs fanées, lignes de balayage, "
                "bruit, couleurs qui bavent, petits sauts au démarrage."
            ),
            default_duration_us=4_000_000,
            effects=(
                EffectCurve("vhs", (
                    _p("avant", 0.0, "hold"), _p("debut", 100.0, "hold"),
                    _p("fin", 100.0, "hold"), _p("retour", 0.0, "hold"),
                )),
                EffectCurve("decalage_rvb", (
                    _p("avant", 0.0, "hold"), _p("debut", 90.0, "hold"),
                    _p("+0.1", 20.0, "hold"), _p("+0.25", 70.0, "hold"),
                    _p("+0.35", 15.0, "hold"), _p("fin", 15.0, "hold"),
                    _p("retour", 0.0, "hold"),
                )),
            ),
            sound="glitch",
            release_us=0,
        ),
        Recipe(
            key="flashback",
            durable=True,
            label="Flashback",
            family="ambiance",
            description=(
                "Retour dans le passé : flash blanc, image sépia, floue et "
                "lumineuse, puis retour au présent. Whoosh à l'entrée."
            ),
            default_duration_us=4_000_000,
            effects=(
                EffectCurve("flash", (
                    _p("avant", 0.0, "linear"), _p("debut", 100.0, "ease_out:40"),
                    _p("+0.35", 0.0, "linear"), _p("fin-0.2", 0.0, "linear"),
                    _p("fin", 80.0, "ease_out:40"), _p("retour", 0.0, "linear"),
                )),
                EffectCurve("sepia", (
                    _p("avant", 0.0, "hold"), _p("debut", 75.0, "hold"),
                    _p("fin", 75.0, "hold"), _p("retour", 0.0, "hold"),
                )),
                EffectCurve("halo", (
                    _p("avant", 0.0, "hold"), _p("debut", 60.0, "hold"),
                    _p("fin", 60.0, "hold"), _p("retour", 0.0, "hold"),
                )),
                EffectCurve("vignette", (
                    _p("avant", 0.0, "hold"), _p("debut", 60.0, "hold"),
                    _p("fin", 60.0, "hold"), _p("retour", 0.0, "hold"),
                )),
            ),
            sound="whoosh",
            release_us=300_000,
        ),
        Recipe(
            key="sous_leau",
            durable=True,
            label="Sous l'eau",
            family="ambiance",
            description=(
                "Image bleutée, adoucie, qui tangue lentement, et voix étouffée "
                "comme sous l'eau, avec des bulles : rêve, plongée, souvenir flou."
            ),
            default_duration_us=4_000_000,
            zoom=(_p("avant", 1.0, "linear"), _p("debut", 1.06, "ease_out:40"),
                  _p("fin", 1.06, "smooth"), _p("retour", 1.0)),
            effects=(
                # V0.10.5 : la voix aussi passe « sous l'eau ».
                EffectCurve("voix_sous_leau", amount=100.0),
                EffectCurve("sous_leau", (
                    _p("avant", 0.0, "linear"), _p("+0.3", 100.0, "linear"),
                    _p("fin", 100.0, "smooth"), _p("retour", 0.0),
                )),
                EffectCurve("tremblement", (
                    _p("avant", 0.0, "linear"), _p("+0.3", 45.0, "linear"),
                    _p("fin", 45.0, "smooth"), _p("retour", 0.0),
                )),
            ),
            sound="bulles",
            release_us=400_000,
        ),
        Recipe(
            key="cinema",
            durable=True,
            label="Cinéma",
            family="ambiance",
            description=(
                "Format cinéma : bandes noires qui arrivent en douceur, couleurs "
                "chaudes et contrastées, léger rapprochement."
            ),
            default_duration_us=5_000_000,
            zoom=(_p("debut", 1.0, "linear"), _p("fin", 1.05, "linear")),
            effects=(
                EffectCurve("bandes_cinema", (
                    _p("avant", 0.0, "linear"), _p("+0.6", 100.0, "linear"),
                    _p("fin", 100.0, "smooth"), _p("retour", 0.0),
                )),
                EffectCurve("vignette", (
                    _p("avant", 0.0, "linear"), _p("+0.6", 30.0, "linear"),
                    _p("fin", 30.0, "smooth"), _p("retour", 0.0),
                )),
            ),
            release_us=600_000,
        ),
        # V0.11.4 : demandé par Clément (« pas d'effet juste noir et blanc ? »).
        Recipe(
            key="noir_et_blanc",
            durable=True,
            label="Noir et blanc",
            family="ambiance",
            description=(
                "Tout le clip en noir et blanc, sans autre changement. (Aussi dans "
                "« + Ajouter un effet » › Looks, réglable de 0 à 100 %.)"
            ),
            default_duration_us=5_000_000,
            effects=(EffectCurve("noir_blanc", amount=100.0),),
            release_us=0,
        ),
        # -- Humour (V0.10.3) -----------------------------------------------
        Recipe(
            key="moment_gene",
            label="Moment gênant",
            family="humour",
            description=(
                "Silence gênant : l'image se rapproche lentement, perd ses "
                "couleurs… et on entend les criquets."
            ),
            default_duration_us=3_000_000,
            zoom=(_p("debut", 1.0, "ease_in_out:40"), _p("fin", 1.14, "smooth"),
                  _p("retour", 1.0)),
            effects=(
                EffectCurve("noir_blanc", (
                    _p("debut", 0.0, "linear"), _p("fin", 55.0, "smooth"),
                    _p("retour", 0.0),
                )),
            ),
            sound="criquets",
            release_us=200_000,
        ),
        Recipe(
            key="cest_moi",
            label="Arrêt « c'est moi »",
            family="humour",
            description=(
                "Le disque raye, l'image se fige et se resserre en noir et blanc : "
                "« Oui, c'est moi. Vous vous demandez sûrement comment j'en suis "
                "arrivé là… ». Insère un arrêt sur image."
            ),
            default_duration_us=2_500_000,
            zoom=(_p("debut", 1.0, "ease_out:40"), _p("fin", 1.12, "linear")),
            effects=(
                EffectCurve("noir_blanc", (
                    _p("debut", 0.0, "ease_out:40"), _p("+0.25", 85.0, "linear"),
                    _p("fin", 85.0, "linear"),
                )),
                EffectCurve("vignette", amount=40.0),
            ),
            sound="scratch",
            freeze=True,
        ),
        # -- Pro (V0.10.4) ---------------------------------------------------
        Recipe(
            key="zoom_visage",
            label="Zoom sur le visage",
            family="pro",
            description=(
                "Punch-in éclair vers le visage détecté sous la tête de lecture : "
                "le plan se resserre et ramène le visage vers le centre, sans bord "
                "noir. Whoosh."
            ),
            default_duration_us=1_500_000,
            # Zoom par l'effet « Zoom vers un point » centré sur le visage :
            # intensité 60 = ×1,3 (le cadre reste plein, sans bord noir).
            effects=(
                EffectCurve("zoom_point", (
                    _p("debut", 0.0, "ease_out:80"), _p("+0.15", 60.0, "linear"),
                    _p("fin", 60.0, "ease_in:40"), _p("retour", 0.0),
                )),
            ),
            face_anchor=True,
            sound="whoosh",
            release_us=150_000,
        ),
        Recipe(
            key="ken_burns",
            durable=True,
            label="Ken Burns",
            family="pro",
            description=(
                "Zoom lent avec déplacement sur TOUT le clip (début → fin) : rend "
                "vivantes les photos et les plans fixes. Le sens change d'un clip "
                "à l'autre. « Ken Burns photos » l'applique à toutes les photos."
            ),
            default_duration_us=5_000_000,
            # V0.10.5 : plus visible (+22 %) et fait par « Zoom vers un point »
            # dont le centre glisse : le déplacement par la position du clip
            # laissait apparaître un bord noir pendant le zoom.
            effects=(
                EffectCurve("zoom_point", (
                    _p("debut", 0.0, "ease_in_out:20"), _p("fin", 44.0, "linear"),
                )),
            ),
            whole_clip=True,
            alternate_direction=True,
        ),
        Recipe(
            key="fuite_lumiere",
            label="Fuite de lumière",
            family="pro",
            description=(
                "Une lumière chaude orangée traverse l'image puis s'éteint. Posée "
                "sur une coupe, elle fait une transition douce d'un plan à l'autre."
            ),
            default_duration_us=1_600_000,
            effects=(
                EffectCurve("fuite_lumiere", (
                    _p("debut", 0.0, "smooth"), _p("p0.4", 100.0, "smooth"),
                    _p("p0.6", 100.0, "smooth"), _p("fin", 0.0, "linear"),
                )),
            ),
        ),
        Recipe(
            key="film_burn",
            label="Film burn",
            family="pro",
            description=(
                "Pellicule qui brûle : l'image se surexpose dans un éclat orangé "
                "puis revient. Idéal sur une coupe ou un changement de partie."
            ),
            default_duration_us=1_000_000,
            effects=(
                EffectCurve("fuite_lumiere", (
                    _p("debut", 0.0, "ease_in:40"), _p("p0.4", 100.0, "smooth"),
                    _p("fin", 0.0, "linear"),
                )),
                EffectCurve("flash", (
                    _p("debut", 0.0, "ease_in:50"), _p("p0.45", 70.0, "ease_out:40"),
                    _p("p0.75", 0.0, "linear"),
                )),
                EffectCurve("halo", (
                    _p("debut", 0.0, "smooth"), _p("p0.45", 90.0, "smooth"),
                    _p("fin", 0.0, "linear"),
                )),
            ),
            sound="whoosh",
            sound_at="p0.1",
        ),
        Recipe(
            key="censure",
            label="Censure",
            family="pro",
            description=(
                "Bip sur la durée choisie : le son du clip est coupé dessous et le "
                "visage détecté au début est pixellisé (zone fixe). Pour un visage "
                "qui bouge beaucoup, utilisez plutôt Flouter les visages (IA)."
            ),
            default_duration_us=800_000,
            sound="bip",
            censor=True,
            release_us=0,
        ),
    )
}


# V0.17.3 : effets proposés dans l'onglet Sons (posés avec le son choisi).
SOUND_EFFECT_KEYS: tuple[str, ...] = (
    "secousse", "flash_blanc", "zoom_dramatique", "impact", "zoom_brutal", "punch_in",
    "zoom_rebond", "zoom_visage", "dun_dun_dun", "moment_de_verite", "glitch",
    "stroboscope", "moment_gene",
)


def recipes_by_family() -> dict[str, list[Recipe]]:
    grouped: dict[str, list[Recipe]] = {key: [] for key in FAMILIES}
    for recipe in RECIPES.values():
        grouped.setdefault(recipe.family, []).append(recipe)
    return grouped


def resolve_moment(at: str, *, start: int, end: int, frame: int, release_us: int) -> int:
    """Temps (relatif au clip) d'un moment de recette, calé sur les images."""

    frame = max(1, int(frame))

    def snap(value: float) -> int:
        return start + int(round((value - start) / frame)) * frame

    if at == "avant":
        return start - frame
    if at == "debut":
        return start
    if at == "fin":
        return end
    if at == "retour":
        return snap(end + release_us)
    if at.startswith("+"):
        return snap(start + float(at[1:]) * 1_000_000)
    if at.startswith("fin+") or at.startswith("fin-"):
        return snap(end + float(at[3:]) * 1_000_000)
    if at.startswith("p"):
        return snap(start + float(at[1:]) * (end - start))
    raise ValueError(f"Moment de recette inconnu : {at}")


__all__ = [
    "SOUND_EFFECT_KEYS",
    "CurvePoint",
    "EffectCurve",
    "FAMILIES",
    "INTENSITY_FACTORS",
    "INTENSITY_LABELS",
    "RECIPES",
    "Recipe",
    "recipes_by_family",
    "resolve_moment",
]
