"""Connecteur Claude de Cuvio (V0.18.3).

Petit serveur MCP (Model Context Protocol) lancé par Claude Desktop. Il ne
fait rien lui-même : il transmet chaque outil à Cuvio, qui écoute sur ce PC
seulement (127.0.0.1) quand « Autoriser Claude à piloter Cuvio » est coché
dans le menu Claude. Le port et le code secret sont lus dans le fichier du pont
(``%LOCALAPPDATA%\\Cuvio\\claude-bridge.json``).

V0.18.1 : la liste des outils est demandée à Cuvio (une nouvelle version de
Cuvio apporte ses outils sans réinstaller le connecteur), et une copie plus
récente de ce fichier, tenue à jour par Cuvio dans
``%LOCALAPPDATA%\\Cuvio\\Claude``, prend le relais toute seule.

Ce fichier est copié seul dans l'extension Claude Desktop (.mcpb) : il ne doit
dépendre que de la bibliothèque standard de Python.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import sys
import threading
from pathlib import Path

SERVER_VERSION = "1.13.0"
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
BRIDGE_PROTOCOL = 1
TIMEOUT_S = 90.0
POLL_S = 15.0

INSTRUCTIONS = (
    "Cuvio est le logiciel de montage vidéo de l'utilisateur, ouvert sur son PC. Tu es son "
    "monteur et tu as la main sur tout le logiciel : montage, onglet IA (autozoom, "
    "stabilisation, détourage, suivi de sujet, flou des visages, silences, plans), effets de "
    "clip, images-clés, incrustations, couleur, titres, sous-titres, sons, musique et montage "
    "sur la musique. AVANT de monter : get_manual (ce que fait chaque outil) et "
    "get_editing_guide (méthode, rythme, quantités selon le style). Regarde CHAQUE rush "
    "(get_media_frames), pas seulement sa transcription. Un montage qui n'a que des coupes "
    "n'est qu'un dérushage : habille (couleur, zooms variés, sons, titres, inserts, musique, "
    "sous-titres) sans répéter les mêmes effets. Les outils d'habillage acceptent items=[…] : "
    "une catégorie en un appel. Les calculs longs (outils IA, analyse, sous-titres, musique) "
    "renvoient un job_id : get_job wait=45. Chaque outil qui modifie = une étape annulable "
    "(Ctrl+Z) ; si un outil échoue, rien n'est modifié. Après chaque outil, traite "
    "« pas_encore_fait ». Avant de rendre la main : review_edit, corrige, vérifie avec "
    "get_frame. Temps en secondes : timeline pour le montage, source pour les rushs. "
    "Exporter : export_video (l'utilisateur valide). Explique ce que tu fais en français, "
    "simplement. V0.18.6 : illustre ce qui est dit avec des images et vidéos libres "
    "(search_visuals → add_visual), structure avec des cartes animées (add_card), écoute "
    "le son (listen_audio) puisque tu ne peux pas l'entendre, corrige en boucle "
    "(review_edit → fix_edit → corrections à la main → review_edit, 3 tours au plus), "
    "monte dans le style de l'utilisateur (use_style learn), et propose les versions "
    "(make_version 9:16) et la publication (publish_kit : titre, description, chapitres, "
    "miniature, crédits). V0.18.8 : chaque réponse dit sequence_active (make_version, "
    "publish_kit, review_edit, make_highlights acceptent sequence=…) ; manage_sequence range "
    "les séquences ; assemble format=… choisit le format d'une séquence vide ; sons et "
    "musiques libres d'internet (search_audio → add_audio) ; preview_range montre un passage "
    "en mouvement ; make_highlights fait le réel des meilleurs moments ; review_edit "
    "ignore=[type] pour une remarque voulue ; export_video lance l'export lui-même si "
    "l'utilisateur l'a permis. 14 styles de montage (get_editing_guide style=…) : choisis le "
    "plus proche de ses rushs. Position des titres : x vers la droite, y VERS LE BAS "
    "(pixels depuis le centre, y positif = plus bas). V0.18.13 : l'utilisateur demande un "
    "avis, « pas assez dynamique », « que rajouter sur ce clip ? » → expert_review (clip_id, "
    "passage ou tout), réponds en monteur : le diagnostic en 2-3 phrases (les vraies causes, "
    "chiffrées), puis les options par priorité avec le pourquoi ; applique seulement ce qu'il "
    "choisit, puis expert_review de nouveau pour comparer les notes. V0.19.0 : plusieurs "
    "caméras d'une même scène (interview) → create_multicam puis switch_angle. V0.19.1 : "
    "« monte-le », « plus dynamique » sur une séquence multicam → auto_multicam (rhythm "
    "pose / normal / dynamique) puis retouches avec switch_angle ; create_multicam accepte "
    "rhythm pour monter dès la création. V1.12.0 : « où ça devient ennuyeux ? », « c'est "
    "lent » → attention_map (puis fix=rouge) ; « monte-le comme cette vidéo » → copy_style "
    "path=… (vidéo de référence)."
)

_OBJECT = {"type": "object", "additionalProperties": False}

TOOLS: list[dict] = [
    {
        "name": "get_status",
        "title": "État de Cuvio",
        "description": (
            "Projet ouvert dans Cuvio : nom, fichier, modifications non "
            "enregistrées, séquences, format, durée, tête de lecture, sélection, "
            "dernière action annulable."
        ),
        "inputSchema": {**_OBJECT, "properties": {}},
    },
    {
        "name": "get_timeline",
        "title": "Lire la timeline",
        "description": (
            "Montage de la séquence active en JSON : pistes, clips (id, piste, "
            "début, fin, média, passage de la source, vitesse, volume, effets), "
            "titres, transitions, marqueurs. Option : ne garder que ce qui touche "
            "l'intervalle [start, end] en secondes."
        ),
        "inputSchema": {**_OBJECT, "properties": {
            "start": {"type": "number", "minimum": 0, "description": "Début en secondes."},
            "end": {"type": "number", "minimum": 0, "description": "Fin en secondes."},
        }},
    },
    {
        "name": "list_media",
        "title": "Médias du projet",
        "description": (
            "Médias importés dans le projet (id, nom, type, durée, taille, "
            "fréquence, son, nombre d'utilisations dans la timeline, hors ligne)."
        ),
        "inputSchema": {**_OBJECT, "properties": {}},
    },
    {
        "name": "get_transcript",
        "title": "Lire la transcription",
        "description": (
            "Ce qui est dit dans la séquence : sous-titres du projet avec leurs "
            "temps et la personne qui parle. Option : intervalle [start, end] en "
            "secondes, et words=true pour le temps de chaque mot."
        ),
        "inputSchema": {**_OBJECT, "properties": {
            "start": {"type": "number", "minimum": 0},
            "end": {"type": "number", "minimum": 0},
            "words": {"type": "boolean", "default": False},
        }},
    },
    {
        "name": "get_frame",
        "title": "Voir l'image du lecteur",
        "description": (
            "Image du programme telle que le lecteur de Cuvio l'affiche (vidéo, "
            "titres, sous-titres). Sans 'time' : l'image actuelle. Avec 'time' "
            "(secondes) : la tête de lecture y va, puis l'image est renvoyée."
        ),
        "inputSchema": {**_OBJECT, "properties": {
            "time": {"type": "number", "minimum": 0, "description": "Moment en secondes."},
            "width": {"type": "integer", "minimum": 160, "maximum": 1920, "default": 960},
        }},
    },
    {
        "name": "list_commands",
        "title": "Commandes de Cuvio",
        "description": (
            "Commandes de Cuvio (menus, palette Ctrl+K) avec leur raccourci et, "
            "si elles sont grisées, la raison. Option : query pour filtrer."
        ),
        "inputSchema": {**_OBJECT, "properties": {
            "query": {"type": "string", "description": "Mots à chercher (ex. « couper »)."},
        }},
    },
    {
        "name": "search_sounds",
        "title": "Chercher un son ou un mème",
        "description": (
            "Cherche dans l'onglet Sons (pack Cuvio et Ma bibliothèque, mèmes "
            "vidéo compris) : id, titre, catégorie, durée, audio ou vidéo. Ajoute en_ligne : "
            "sons libres Freesound / Openverse (audio_id pour add_sound / add_music)."
        ),
        "inputSchema": {**_OBJECT, "properties": {
            "query": {"type": "string", "default": ""},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 25},
        }},
    },
]


_NUM = {"type": "number"}
_STR = {"type": "string"}
_IDS = {"type": "array", "items": _STR}
_SEGMENT = {"type": "object", "properties": {
    "media_id": {**_STR, "description": "id du média (list_media) ou son nom de fichier"},
    "start": {**_NUM, "description": "début dans la source (s)"},
    "end": {**_NUM, "description": "fin dans la source (s) ; absent = jusqu'à la fin"},
    "track": {**_STR, "description": "piste (V1, V2, A1…) ; défaut : celle de l'outil"},
    "volume_db": _NUM, "muted": {"type": "boolean"}, "speed_percent": _NUM,
    "scale_percent": _NUM, "fade_in": _NUM, "fade_out": _NUM,
}, "required": ["media_id"]}
_CHANGE = {"type": "object", "properties": {
    "clip_id": _STR,
    "start": {**_NUM, "description": "nouveau début sur la timeline (s)"},
    "track": {**_STR, "description": "nouvelle piste (V1, V2, A1…)"},
    "source_in": {**_NUM, "description": "nouveau début dans la source (s)"},
    "source_out": {**_NUM, "description": "nouvelle fin dans la source (s)"},
    "volume_db": _NUM, "muted": {"type": "boolean"},
    "speed_percent": {**_NUM, "description": "100 = normal, 50 = ralenti, 200 = accéléré"},
    "preserve_pitch": {"type": "boolean"},
    "ripple": {"type": "boolean", "description": "vitesse : décaler les clips suivants"},
    "scale_percent": _NUM,
    "position_x": {**_NUM, "description": "pixels depuis le centre, positif = à droite"},
    "position_y": {**_NUM, "description": "pixels depuis le centre, positif = VERS LE BAS"},
    "rotation": _NUM,
    "opacity_percent": _NUM, "fade_in": _NUM, "fade_out": _NUM,
    "audio_fade_in": _NUM, "audio_fade_out": _NUM,
    "fill_frame": {"type": "boolean", "description": "remplir l'image (recadrer)"},
    "green_screen": {"type": "boolean", "description": "retirer le fond vert"},
    "color": {"type": "object", "description": (
        "exposure_ev, contrast_percent, saturation_percent (100 = normal), "
        "temperature_percent, tint_percent, highlights_percent, shadows_percent, "
        "whites_percent, blacks_percent, vibrance_percent, fade_percent")},
}, "required": ["clip_id"]}


_EFFECT = {"type": "object", "properties": {
    "effect": {**_STR, "description": "id de list_effects"},
    "time": {**_NUM, "description": "moment de la timeline (s)"},
    "clip_ids": _IDS, "duration": _NUM,
    "intensity": {**_STR, "enum": ["leger", "normal", "fort"]},
    "with_sound": {"type": "boolean", "default": True}}}
_TITLE = {"type": "object", "properties": {
    "text": _STR, "start": _NUM, "duration": {**_NUM, "default": 3},
    "preset": _STR, "size": {**_NUM, "description": "taille en pixels"},
    "position_x": {**_NUM, "description": "pixels depuis le centre, positif = à droite"},
    "position_y": {**_NUM, "description": "pixels depuis le centre, positif = VERS LE BAS"},
    "animation_in": _STR, "animation_out": _STR, "animation_accent": _STR,
    "behind_subject": {"type": "boolean"}}}
_SOUND = {"type": "object", "properties": {
    "sound_id": _STR, "path": {**_STR, "description": "ou un fichier du PC"},
    "time": _NUM, "track": _STR, "volume_db": _NUM, "effect": _STR,
    "duration": {**_NUM, "description": "mème vidéo : garder seulement ces secondes"}}}
_SPEED = {"type": "object", "properties": {
    "kind": _STR, "time": _NUM, "clip_id": _STR, "duration": _NUM, "speed_percent": _NUM}}


def _tool(name, title, description, properties=None, required=(), *, read=False,
          destructive=False):
    schema = {**_OBJECT, "properties": properties or {}}
    if required:
        schema["required"] = list(required)
    return {"name": name, "title": title, "description": description, "inputSchema": schema,
            "annotations": {"readOnlyHint": read, "destructiveHint": destructive,
                            "openWorldHint": False}}


TOOLS += [
    # -- analyse des rushs (lecture) --------------------------------------------------
    _tool("analyze_rushes", "Analyser les rushs",
          "Lance l'analyse des rushs (tous les médias si media_ids est absent) : plans, "
          "intérêt de l'image, mouvement, visages, et transcription de la parole (mots "
          "datés). Long : renvoie un job_id à suivre avec get_job. Résultats gardés sur "
          "le disque (une 2e fois est immédiate).",
          {"media_ids": _IDS, "transcribe": {"type": "boolean", "default": True},
           "language": {**_STR, "default": "fr", "description": "fr, en… ou vide = détecter"},
           "vocabulary": {**_STR, "description": "prénoms, lieux, mots rares à bien reconnaître"}},
          read=True),
    _tool("get_job", "Suivre un travail",
          "Avancement d'un travail (analyse, sous-titres). wait (s, ≤ 45) attend la fin ; "
          "cancel=true l'arrête.",
          {"job_id": _STR, "wait": _NUM, "cancel": {"type": "boolean"}}, ["job_id"], read=True),
    _tool("get_rush_analysis", "Lire l'analyse d'un rush",
          "Pour un média analysé : parole (phrases avec temps de la source), silences, plans, "
          "un chiffre 0-9 par seconde (intérêt de l'image, mouvement, visages, parle), "
          "meilleurs moments. start/end limitent l'intervalle ; words=true donne les mots.",
          {"media_id": _STR, "start": _NUM, "end": _NUM, "words": {"type": "boolean"}},
          ["media_id"], read=True),
    _tool("get_media_frames", "Voir les images d'un rush",
          "Planche d'images d'un média (temps de la source écrits dessus) : times précis, "
          "ou count images réparties entre start et end.",
          {"media_id": _STR, "times": {"type": "array", "items": _NUM},
           "count": {"type": "integer", "minimum": 1, "maximum": 24, "default": 8},
           "start": _NUM, "end": _NUM,
           "width": {"type": "integer", "minimum": 120, "maximum": 640, "default": 320},
           "columns": {"type": "integer", "minimum": 1, "maximum": 6, "default": 4}},
          ["media_id"], read=True),
    _tool("list_effects", "Catalogue",
          "Effets (zooms, secousses, ambiances…), transitions, styles et animations de titres, "
          "styles de sous-titres, réglages d'export.", read=True),
    # -- montage ------------------------------------------------------------------
    _tool("import_media", "Importer des médias",
          "Importe des fichiers (ou tous les médias d'un dossier) dans le projet.",
          {"paths": {**_IDS, "description": "chemins de fichiers ou de dossiers sur ce PC"}},
          ["paths"]),
    _tool("new_sequence", "Nouvelle séquence",
          "Crée une séquence vide et l'ouvre (pour monter sans toucher au reste).",
          {"name": _STR}),
    _tool("open_sequence", "Ouvrir une séquence", "Ouvre une séquence (id ou nom).",
          {"sequence": _STR}, ["sequence"]),
    _tool("manage_sequence", "Ranger les séquences",
          "action list (séquences et laquelle est active), rename (sequence, name), delete "
          "(sequence : supprime une copie en trop, Ctrl+Z la rend), duplicate (sequence, name).",
          {"action": {**_STR, "enum": ["list", "rename", "delete", "duplicate"],
                      "default": "list"}, "sequence": _STR, "name": _STR}),
    _tool("assemble", "Poser des passages de rushs",
          "Pose des passages de rushs à la suite, dans l'ordre (montage bout à bout). "
          "at = temps de la timeline où commencer (défaut : à la fin de la piste). Une seule "
          "étape d'annulation. Renvoie les clip_id. Séquence vide : format = celui demandé "
          "(format=16:9, 9:16, 1:1, 4:5) ou celui de la MAJORITÉ des plans (auto) ; la réponse "
          "dit le format et combien de plans sont dans l'autre sens. Ce n'est que le "
          "dérushage : habille ensuite (get_editing_guide).",
          {"segments": {"type": "array", "items": _SEGMENT},
           "track": {**_STR, "default": "V1"},
           "format": {**_STR, "enum": ["auto", "garder", "16:9", "9:16", "1:1", "4:5"],
                      "default": "auto"},
           "at": {"description": "secondes, ou \"end\"", "default": "end"}},
          ["segments"]),
    _tool("edit_clips", "Régler des clips",
          "Change des clips : place (start, track), passage de la source (source_in/out), "
          "vitesse, volume, muet, taille, position, rotation, opacité, fondus, couleur, "
          "remplir l'image, fond vert.",
          {"changes": {"type": "array", "items": _CHANGE}}, ["changes"]),
    _tool("split", "Couper", "Coupe les clips à ces temps de la timeline (clip_ids : seulement ceux-là).",
          {"time": _NUM, "times": {"type": "array", "items": _NUM}, "clip_ids": _IDS}),
    _tool("delete_clips", "Supprimer des clips",
          "Supprime des clips ; ripple=true (défaut) referme les trous sur leur piste. "
          "everywhere=true : retire le plan ET ce qu'il y a au-dessus / dessous au même "
          "moment (sons, titres, sous-titres) et referme tout le montage.",
          {"clip_ids": _IDS, "ripple": {"type": "boolean", "default": True},
           "everywhere": {"type": "boolean", "default": False}}, ["clip_ids"],
          destructive=True),
    _tool("cut_ranges", "Retirer des passages",
          "Retire des passages [début, fin] de toute la timeline (toutes les pistes) et "
          "referme : idéal pour enlever hésitations, silences, ratés. Temps de la timeline. Un "
          "bord à moins de 3 images d'un bord de clip est calé dessus ; en cas d'échec, "
          "l'erreur nomme les deux clips et la piste.",
          {"ranges": {"type": "array", "items": {"type": "array", "items": _NUM,
                                                  "minItems": 2, "maxItems": 2}}},
          ["ranges"], destructive=True),
    _tool("apply_effect", "Poser des effets",
          "Pose un ou plusieurs effets de list_effects (items=[{effect, time|clip_ids, "
          "intensity, duration, with_sound}], une seule étape) : zooms (punch_in, zoom_rebond, "
          "zoom_brutal, zoom_dramatique, zoom_visage…) sur les phrases fortes, secousse, flash, "
          "glitch, VHS, cinéma, noir et blanc, censure… ; zoom_alterne (un plan sur deux plus "
          "serré), fond_flou, ken_burns_photos. time = moment de la timeline ; l'effet "
          "s'arrête à la fin du clip (il ne déborde plus sur le suivant).",
          {"items": {"type": "array", "items": _EFFECT},
           **_EFFECT["properties"]}),
    _tool("add_title", "Ajouter des titres",
          "Textes à l'écran, un ou plusieurs (items=[…], une seule étape) : accroche, "
          "chapitres, mots-clés en gros. preset = style de list_effects : donné à côté de "
          "items, il vaut pour chaque titre (et le dernier preset utilisé reste le défaut) ; "
          "position en pixels depuis le centre (y positif = vers le BAS) ; animations "
          "d'entrée, de sortie, d'accent ; behind_subject : texte derrière la personne.",
          {"items": {"type": "array", "items": _TITLE}, **_TITLE["properties"]}),
    _tool("edit_title", "Modifier un titre", "Texte, place, durée, position, animations.",
          {"title_id": _STR, "text": _STR, "start": _NUM, "duration": _NUM,
           "position_x": _NUM, "position_y": _NUM, "scale_percent": _NUM,
           "opacity_percent": _NUM, "animation_in": _STR, "animation_out": _STR,
           "animation_accent": _STR}, ["title_id"]),
    _tool("delete_title", "Supprimer un titre", "Supprime un titre (title_id de get_timeline).", {"title_id": _STR}, ["title_id"],
          destructive=True),
    _tool("add_transition", "Ajouter une transition",
          "Transition sur la coupe vidéo la plus proche de time (ou de chaque temps de times). "
          "120 transitions (list_effects → transitions : id, nom, famille) : fondus, morph cut "
          "(raccord invisible dans une interview), mise au point, lumière (fuites, reflets, "
          "flashs), whip pan, zoom punch, rampe de vitesse, glissements élastiques, volets, "
          "formes, écran partagé, kaléidoscope, miroir, goutte d'eau, encre, fumée, pinceau, "
          "papier déchiré, rétro (RVB, VHS, pellicule, datamosh), passage derrière le sujet "
          "(plan A détouré), révélation par un texte / un logo… Marche aussi entre deux plans "
          "entiers. Un son (whoosh, flash, glitch) est posé automatiquement sur la coupe, sauf "
          "sound=false. Réglages : pro_zoom_point → point_x / point_y (%), pro_text_reveal → "
          "text, pro_logo_reveal → logo_path.",
          {"time": _NUM, "times": {"type": "array", "items": _NUM},
           "kind": {**_STR, "default": "crossfade"}, "duration": {**_NUM, "default": 0.5},
           "sound": {"type": "boolean", "default": True},
           "point_x": _NUM, "point_y": _NUM, "text": _STR, "logo_path": _STR}),
    _tool("add_sound", "Poser des sons et des mèmes",
          "Pose un ou plusieurs sons / mèmes vidéo de search_sounds (items=[{sound_id, time, "
          "volume_db, effect, duration}], une seule étape), chacun sur une piste libre. "
          "effect : effet visuel posé avec (list_effects → effets_avec_son). duration : "
          "raccourcir un mème vidéo.",
          {"items": {"type": "array", "items": _SOUND}, **_SOUND["properties"],
           "audio_id": {**_STR, "description": "son libre de search_sounds (en_ligne) ou "
                        "search_audio : téléchargé puis posé à time"}}),
    _tool("add_music", "Ajouter une musique",
          "Musique de fond (fichier, média du projet ou son de la bibliothèque), à la longueur "
          "du montage, fondus, baissée sous la voix (duck).",
          {"path": _STR, "media_id": _STR, "sound_id": _STR, "audio_id": _STR, "start": _NUM,
           "source_start": _NUM, "source_end": _NUM, "volume_db": {**_NUM, "default": -14},
           "fade_in": _NUM, "fade_out": _NUM, "track": {**_STR, "default": "A2"},
           "fit_to_edit": {"type": "boolean", "default": True},
           "loop": {"type": "boolean", "default": True,
                    "description": "répéter la musique jusqu'à la fin du montage"},
           "duck": {"type": "boolean", "default": True}}),
    _tool("color_grade", "Corriger la couleur",
          "Couleur des plans (clip_ids, ou tous) : mode auto (chaque plan corrigé d'après ses "
          "images, en tâche de fond → get_job ; then = preset appliqué ensuite), harmonize "
          "(plans rapprochés de reference_clip_id), un preset (punchy, chaud, froid, cinema, "
          "pastel, noir_et_blanc, neutre), lut (nom de list_effects), values (réglages précis).",
          {"mode": {**_STR, "default": "auto"}, "clip_ids": _IDS, "intensity": _NUM,
           "reference_clip_id": _STR, "lut": _STR, "values": {"type": "object"},
           "then": {"type": "object", "description": "réglages ajoutés après l'auto"}}),
    _tool("speed_effect", "Effets de vitesse",
          "Un ou plusieurs (items=[…], une étape) : ralenti_dramatique, acceleration, "
          "deceleration (rampes), arret_sur_image (duration), rembobinage, inverser, vitesse "
          "(speed_percent ; ex. 300 pour accélérer un trajet). time ou clip_id.",
          {"items": {"type": "array", "items": _SPEED}, **_SPEED["properties"]}),
    _tool("clean_audio", "Voix propre",
          "Débruitage, égaliseur et compresseur sur les plans qui parlent (clip_ids ou tous).",
          {"clip_ids": _IDS}),
    _tool("get_editing_guide", "Méthode de montage",
          "À lire avant de monter : méthode pas à pas, rythme, nombre de zooms / sons / mèmes "
          "par minute, titres, couleur, musique selon le style : vlog_fun, short_viral, "
          "cinematique, tuto, reaction_commentaire, storytime, podcast_interview, "
          "documentaire, clip_musical, meme_humour, promo_produit, evenement_souvenir, "
          "gaming, actu_explainer ; et ce qui manque encore au montage. Style non donné par "
          "l'utilisateur : choisis le plus proche de ses rushs.",
          {"style": {**_STR, "default": "vlog_fun"}}, read=True),
    _tool("add_marker", "Poser des marqueurs", "Un marqueur (time, name) ou plusieurs (markers).",
          {"time": _NUM, "name": _STR,
           "markers": {"type": "array", "items": {"type": "object", "properties": {
               "time": _NUM, "name": _STR}}}}),
    _tool("make_subtitles", "Sous-titrer le montage",
          "Transcrit le montage et pose les sous-titres (incrustés). style : list_effects. "
          "sensitive=true : voix couverte (film, musique) ou loin du micro. Le résultat liste "
          "passages_sans_sous_titres. Long : renvoie un job_id (get_job).",
          {"language": {**_STR, "default": "fr"}, "style": _STR, "vocabulary": _STR,
           "burn_in": {"type": "boolean", "default": True},
           "sensitive": {"type": "boolean", "default": False}}),
    _tool("select", "Sélectionner des clips",
          "Sélectionne ces clips dans la timeline (pour run_command).", {"clip_ids": _IDS}),
    _tool("seek", "Déplacer la tête de lecture", "Place la tête de lecture à time (s).", {"time": _NUM}, ["time"]),
    _tool("run_command", "Lancer une commande de Cuvio",
          "Lance une commande de list_commands (menus, outils IA…) sur la sélection et la "
          "tête de lecture. Une commande qui ouvre une fenêtre attend l'utilisateur.",
          {"command_id": _STR}, ["command_id"]),
    _tool("undo", "Annuler", "Annule les dernières étapes (steps).", {"steps": {"type": "integer"}}),
    _tool("redo", "Rétablir", "Rétablit les étapes annulées (steps).", {"steps": {"type": "integer"}}),
    _tool("save_project", "Enregistrer le projet",
          "Enregistre le projet (path pour un nouveau fichier .cuvio.json). Écraser un autre "
          "fichier demande la confirmation de l'utilisateur.", {"path": _STR}),
    _tool("export_video", "Exporter la vidéo",
          "Exporte la séquence active (preset de list_effects, path). Si l'utilisateur l'a "
          "permis (menu Claude, actif par défaut), l'export part directement, sans écraser "
          "un fichier (nouveau nom) ; sinon la fenêtre s'ouvre et il clique sur Exporter. "
          "Suivi : get_status (exports).", {"path": _STR, "preset": _STR,
                                            "direct": {"type": "boolean", "default": True}}),
    _tool("exchange_xml", "Échanger avec Premiere / DaVinci",
          "action=export : la séquence active en XML Final Cut Pro 7 (path .xml, target "
          "premiere ou resolve) que Premiere Pro et DaVinci Resolve importent. action=import : "
          "un XML de Premiere / Resolve (FCP 7 XML ou .fcpxml) ou un projet Premiere (.prproj ; "
          "sequence = nom de la séquence, sinon la plus fournie) devient une nouvelle séquence.",
          {"action": {**_STR, "default": "export"}, "path": _STR,
           "target": {**_STR, "default": "premiere"}, "sequence": _STR}),
]

# -- V0.18.3 : tout Cuvio -----------------------------------------------------------------

_CLIPS = {"clip_ids": _IDS, "clip_id": _STR}
_RECT = {"type": "array", "items": _NUM, "minItems": 4, "maxItems": 4,
         "description": "[x, y, largeur, hauteur] en fractions (0-1) de l'image SOURCE "
                        "(lue sur get_media_frames)"}
_CLIP_EFFECT = {"type": "object", "properties": {
    **_CLIPS, "time": {**_NUM, "description": "ou le clip vidéo du dessus à ce temps"},
    "effect": {**_STR, "description": "id de list_effects › effets_pile"},
    "amount": {**_NUM, "description": "intensité 0-100"},
    "keyframes": {"type": "array", "items": {"type": "array"},
                  "description": "[[temps timeline (s), intensité, easing?], …] pour animer"},
    "zone": {**_RECT, "description": "censure_zone : [x, y, l, h] de l'image"},
    "remove": {"type": "boolean"}}}
_KEYFRAME = {"type": "object", "properties": {
    "time": {**_NUM, "description": "temps de la timeline (s), dans le clip"},
    "scale": {**_NUM, "description": "taille % (100 = image entière visible)"},
    "x": {**_NUM, "description": "position en pixels depuis le centre"}, "y": _NUM,
    "rotation": {**_NUM, "description": "degrés"}, "opacity": {**_NUM, "description": "%"},
    "easing": {**_STR, "description": "douce, lineaire, fixe, accelere, ralentit, "
                                      "accelere_ralentit"}}, "required": ["time"]}
_ANIMATE = {"type": "object", "properties": {
    "clip_id": _STR, "keyframes": {"type": "array", "items": _KEYFRAME},
    "clear": {"type": "boolean", "description": "retirer d'abord les animations du clip"}},
    "required": ["clip_id"]}
_LAYOUT = {"type": "object", "properties": {
    **_CLIPS, "time": _NUM,
    "preset": {**_STR, "description": "list_effects › mises_en_page (pip_haut_droite, "
                                      "duo_cote, moitie_haut…)"},
    "border": {**_NUM, "description": "épaisseur %"}, "border_color": _STR,
    "corner_radius": {**_NUM, "description": "%"},
    "blend_mode": {**_STR, "description": "list_effects › modes_de_fusion"},
    "crop": {"type": "object", "description": "left, right, top, bottom en %"},
    "crop_ratio": _STR, "flip": {"type": "boolean", "description": "miroir horizontal"}}}
_AUDIO = {"type": "object", "properties": {
    "clip_id": _STR, "action": {**_STR, "enum": ["j_cut", "l_cut", "detach"]},
    "seconds": {**_NUM, "default": 0.8}}, "required": ["clip_id", "action"]}
_JOB = " Long : renvoie un job_id (get_job wait=45)."

TOOLS += [
    _tool("get_manual", "Manuel de Cuvio",
          "Tout ce que Cuvio sait faire, outil par outil (dérushage, cadrage, image, rythme, "
          "texte, son, vérification), et des recettes d'habillage (réaction drôle, "
          "révélation, flashback, changement de lieu…). À lire une fois avant de monter.",
          {"topic": _STR}, read=True),
    _tool("create_multicam", "Créer une séquence multicam",
          "Interview ou scène filmée par plusieurs caméras (plan large, plan serré, une "
          "caméra par personne), avec parfois un micro à part : cale tout par le son et crée "
          "une séquence multicam (un angle par caméra sur V1, le micro choisi sur A1, les "
          "autres micros sur A2/A3). Puis switch_angle pour monter. Dit si un calage est "
          "douteux (média sans son, sons trop différents). UNE SEULE vidéo (interview, "
          "podcast, vlog face caméra filmés avec un seul appareil) : faux multicam — plan "
          "large + un plan serré par personne (visages trouvés automatiquement), monté selon "
          "qui parle (reconnu à la voix) avec le plan large pendant les rires (rhythm normal "
          "par défaut)." + _JOB,
          {"media_ids": _IDS, "audio_media_id": {**_STR, "description": "son principal ; "
                                                    "par défaut : un micro à part, sinon le son "
                                                    "le plus net"},
           "extra_mics": {"type": "boolean", "default": True},
           "start_angle_media_id": {**_STR, "description": "caméra de départ (plan large)"},
           "name": _STR,
           "rhythm": {"type": "string", "enum": ["un", "pose", "normal", "dynamique"],
                      "description": "montage automatique dès la création (un = un seul "
                                     "angle, à monter ensuite)"},
           "mode": {"type": "string", "enum": ["auto", "musique", "parole"]}},
          ["media_ids"]),
    _tool("auto_multicam", "Montage multicam automatique",
          "Séquence multicam ouverte : Cuvio monte tout seul. rhythm : pose (plans de 6 à "
          "12 s), normal (3 à 7 s), dynamique (1,5 à 4 s). mode : musique (changements sur "
          "les temps, de préférence au 1er temps de la mesure, plans plus courts quand la "
          "musique est forte, plan large au début d'une partie), parole (la caméra de celui "
          "qui parle, d'après le micro de chaque caméra ; coupes dans les pauses ; plan large "
          "pour les échanges rapides), auto (Cuvio écoute et choisit). Jamais deux fois le "
          "même angle d'affilée ; musique : une caméra principale (la plus vivante : "
          "mouvement, visages ; main_angle pour la choisir) montrée le plus, un plan large "
          "pour situer, les caméras fixes en plans de coupe courts ; le résultat dit les "
          "rôles. Caméras floues ou noires évitées. Remplace les plans de V1 "
          "(une étape d'annulation). variant=1, 2… : autre version avec les mêmes réglages. "
          "Analyse longue la première fois (son et images de chaque caméra), immédiate "
          "ensuite." + _JOB,
          {"rhythm": {"type": "string", "enum": ["pose", "normal", "dynamique"]},
           "mode": {"type": "string", "enum": ["auto", "musique", "parole"]},
           "variant": {"type": "integer", "minimum": 0},
           "trim_silence": {"type": "boolean",
                            "description": "par défaut vrai : la séquence est raccourcie à la "
                                           "partie où le son principal se fait entendre (intro "
                                           "vide et silence de fin retirés) ; false pour tout "
                                           "garder"},
           "main_angle": {"type": "integer", "minimum": 1,
                          "description": "caméra principale (montrée le plus) ; par défaut "
                                         "la plus vivante"},
           "audio_media_id": {**_STR, "description": "changer le son principal (A1) : un "
                                                     "des sons calés (micro, table de "
                                                     "mixage, caméra)"},
           "sequence": _STR}),
    _tool("switch_angle", "Changer d'angle (multicam)",
          "Séquence multicam : cuts=[{time, angle}] coupe V1 à chaque temps (s) et passe la "
          "suite sur l'angle (1 = premier angle) ; ou clip_ids + angle pour des plans entiers. "
          "Une seule étape d'annulation. Montre la personne qui parle, le plan large pour les "
          "échanges rapides et les rires, une réaction de celui qui écoute de temps en temps ; "
          "pas de plan de moins de 1,5 s.",
          {"cuts": {"type": "array", "items": {"type": "object", "properties": {
              "time": _NUM, "angle": {"type": "integer"}}, "required": ["time", "angle"]}},
           "clip_ids": _IDS, "angle": {"type": "integer"}, "sequence": _STR}),
    _tool("expert_review", "Expertise de montage",
          "L'œil d'un monteur sur un clip, un passage ou tout le montage, quand l'utilisateur "
          "demande un avis ou comment l'améliorer (« pas assez dynamique », « quel effet "
          "rajouter sur ce clip ? », « c'est ennuyeux »). Mesure DANS les plans, seconde par "
          "seconde : mouvement de l'image, volume, parole datée, coupes, zooms, sons, titres "
          "→ notes sur 10 (rythme, image, son, accroche, habillage), les vraies causes dans "
          "l'ordre, temps morts, blancs entre les phrases, plans figés, pics laissés sans "
          "ponctuation, puis des options classées avec le pourquoi et l'appel d'outil prêt. "
          "Explique, propose, n'applique que ce qu'il choisit. clip_id = un seul clip ; "
          "start/end = un passage ; rien = tout. goal : dynamique, emotion, clarte, humour, "
          "retention. feedback : l'avis reçu, tel quel." + _JOB,
          {"clip_id": _STR, "start": _NUM, "end": _NUM, "sequence": _STR,
           "style": {**_STR, "default": "vlog_fun"},
           "goal": {**_STR, "enum": ["dynamique", "emotion", "clarte", "humour", "retention"],
                    "default": "dynamique"},
           "feedback": {**_STR, "description": "ce qu'on a dit à l'utilisateur sur sa vidéo"}},
          read=True),
    _tool("review_edit", "Relire le montage",
          "Relecture de monteur : plans trop longs, passages où rien ne se passe, effets et "
          "sons répétés, bandes noires, plans sans couleur, rushs pas regardés, photos pas "
          "utilisées, accroche, musique, sous-titres — avec le temps et la correction. À "
          "lancer avant de rendre la main, puis après les corrections. Chaque remarque a un "
          "type : ignore=[type] la fait taire pour de bon sur cette séquence (décision "
          "prise : pas de musique, rushs écartés…), unignore=[type] la remet.",
          {"style": {**_STR, "default": "vlog_fun"}, "sequence": _STR,
           "ignore": {"type": "array", "items": _STR},
           "unignore": {"type": "array", "items": _STR}}, read=True),
    # onglet IA
    _tool("auto_zoom", "Autozoom (onglet IA)",
          "Zooms doux automatiques pendant la parole, en suivant le visage : idéal pour les "
          "plans face caméra. clip_ids (défaut : V1)." + _JOB,
          {**_CLIPS, "intensity": {**_NUM, "default": 12, "description": "zoom % (8-25)"},
           "follow_face": {"type": "boolean", "default": True},
           "min_speech": {**_NUM, "default": 0.7}, "transition": {**_NUM, "default": 0.65},
           "replace": {"type": "boolean", "default": True}}),
    _tool("stabilize", "Stabiliser (onglet IA)",
          "Stabilise les plans qui tremblent (léger zoom)." + _JOB,
          {**_CLIPS, "mode": {**_STR, "enum": ["douce", "forte", "maximale"],
                              "default": "douce"}}),
    _tool("cutout_subject", "Détourer (onglet IA)",
          "Détoure la personne d'un clip (ou un objet : rect) : fond flou (portrait), couleur, "
          "transparent (on voit les pistes du dessous), original (pour mettre un titre "
          "derrière elle : add_title behind_subject=true)." + _JOB,
          {"clip_id": _STR, "background": {**_STR, "enum": ["flou", "couleur", "transparent",
                                                           "original"], "default": "flou"},
           "blur": _NUM, "color": _STR, "softness": _NUM,
           "quality": {**_STR, "enum": ["haute", "rapide"]}, "rect": _RECT,
           "time": {**_NUM, "description": "temps timeline où rect est vu"}}, ["clip_id"]),
    _tool("blur_faces", "Flouter des visages (onglet IA)",
          "Trouve les visages d'un clip et floute : who='autres' (tous sauf la personne "
          "principale), 'tous', ou [numéros de personnes]." + _JOB,
          {"clip_id": _STR, "who": {"description": "autres | tous | [1, 3]"},
           "style": {**_STR, "enum": ["flou", "flou_fort"]}}, ["clip_id"]),
    _tool("reframe_subject", "Cadrer sur un sujet (onglet IA)",
          "Suit une personne ou un objet (rect vu sur get_media_frames) et cadre la vidéo "
          "dessus, sans bord noir : un rush paysage dans un Short 9:16 garde la personne au "
          "centre. zoom ≥ 1 en plus. follow_title_ids : des titres suivent le sujet." + _JOB,
          {"clip_id": _STR, "rect": _RECT, "time": _NUM, "zoom": {**_NUM, "default": 1.0},
           "kind": {**_STR, "enum": ["auto", "person", "object"]},
           "follow_title_ids": _IDS}, ["clip_id", "rect"]),
    _tool("detect_scenes", "Couper aux changements de plan (onglet IA)",
          "Trouve les changements de plan d'un rush et le coupe à chacun (apply=false : "
          "seulement les temps)." + _JOB,
          {**_CLIPS, "sensitivity": {**_NUM, "default": 55}, "min_interval": _NUM,
           "apply": {"type": "boolean", "default": True}}),
    _tool("remove_silences", "Retirer les silences (onglet IA)",
          "Silences de chaque clip qui parle : retirés et refermés (remove) ou accélérés "
          "(speed_up, speed 2-6). À faire AVANT l'habillage (les clips bougent)." + _JOB,
          {**_CLIPS, "action": {**_STR, "enum": ["remove", "speed_up"], "default": "remove"},
           "speed": {**_NUM, "default": 4}, "threshold_db": {**_NUM, "default": -38},
           "min_silence": {**_NUM, "default": 0.5}, "margin_before": _NUM,
           "margin_after": _NUM}, destructive=True),
    # effets, images-clés, incrustations
    _tool("clip_effects", "Effets du clip",
          "Pile d'effets d'un clip (list_effects › effets_pile) : vignette, grain, lueur, "
          "fuite de lumière, looks, VHS, flou de mouvement, bandes cinéma, cadre photo, "
          "censure de zone… intensité fixe (amount) ou animée (keyframes). items=[…] en un "
          "appel ; remove=true pour retirer.",
          {"items": {"type": "array", "items": _CLIP_EFFECT}, **_CLIP_EFFECT["properties"]}),
    _tool("animate_clip", "Animer des clips (images-clés)",
          "Mouvements sur mesure : images-clés de taille, position, rotation, opacité avec "
          "easing (poussée lente 100→110 %, travelling, glissé d'entrée, zoom vers un détail, "
          "Ken Burns d'une photo). items=[{clip_id, keyframes:[…]}].",
          {"items": {"type": "array", "items": _ANIMATE}, **_ANIMATE["properties"]}),
    _tool("layout_clips", "Incrustations et cadre",
          "Image dans l'image, écran partagé, bordure, coins arrondis, mode de fusion, "
          "recadrage, miroir. Pour un insert : clip sur V2 au-dessus du plan principal.",
          {"items": {"type": "array", "items": _LAYOUT}, **_LAYOUT["properties"]}),
    _tool("set_format", "Format de la séquence",
          "16:9, 9:16 (Short / Reel / TikTok), 1:1, 4:5 ; reframe=true agrandit chaque plan "
          "pour remplir l'image.",
          {"format": _STR, "reframe": {"type": "boolean", "default": True},
           "fill": {"type": "boolean", "default": True}}, ["format"]),
    _tool("audio_edit", "Coupes J / L, son détaché",
          "j_cut : la voix du plan arrive avant son image ; l_cut : elle continue sur le plan "
          "suivant ; detach : son du clip sur une piste audio. items=[…].",
          {"items": {"type": "array", "items": _AUDIO}, **_AUDIO["properties"]}),
    _tool("edit_subtitles", "Corriger les sous-titres",
          "changes=[{id, text, start, end}] (id de get_transcript) pour corriger noms et "
          "fautes ; delete=[id] ; add=[{start, end, text}] (écrire un sous-titre là où rien "
          "n'a été entendu) ; regroup={max_words, max_lines} ; style ; position_y_percent "
          "(0 haut - 100 bas) ; word_effect (highlight, karaoke, emphasis, reveal…) ; visible ; "
          "to_titles (change les sous-titres en titres modifiables).",
          {"changes": {"type": "array", "items": {"type": "object", "properties": {
              "id": _STR, "text": _STR, "start": _NUM, "end": _NUM}}},
           "delete": _IDS, "regroup": {"type": "object"}, "style": _STR,
           "add": {"type": "array", "items": {"type": "object", "properties": {
               "start": _NUM, "end": _NUM, "text": _STR}}},
           "position_y_percent": _NUM, "word_effect": _STR, "visible": {"type": "boolean"},
           "to_titles": {"type": "boolean"}}),
    _tool("music_beats", "Temps de la musique",
          "Temps, premiers temps des mesures, tempo et parties (intro, refrain, drop…) d'une "
          "musique, en temps de la TIMELINE si elle y est posée : pour couper et poser les "
          "effets sur la musique. clip_id ou media_id (défaut : la musique du montage).",
          {"clip_id": _STR, "media_id": _STR, "start": _NUM, "end": _NUM}, read=True),
    _tool("music_edit", "Montage sur la musique",
          "Nouvelle séquence montée sur les temps d'une musique avec les meilleurs moments "
          "des rushs (visages, sourires, mouvement), comme Fichier › Nouveau montage sur la "
          "musique. pace calme / auto / energique." + _JOB,
          {"music_media_id": _STR, "media_ids": _IDS,
           "pace": {**_STR, "enum": ["calme", "auto", "energique"], "default": "auto"},
           "name": _STR, "transitions": _STR, "slow_motion": {"type": "boolean"},
           "opening_title": _STR, "closing_title": _STR,
           "punches": {"type": "boolean", "default": True},
           "whole_music": {"type": "boolean"}}, ["music_media_id"]),
    _tool("swap_moment", "Autre moment du rush",
          "Garde la place et la durée d'un plan, montre un autre moment fort du rush (ou "
          "d'un autre rush : other_rush). items=[…].",
          {"items": {"type": "array", "items": {"type": "object", "properties": {
              "clip_id": _STR, "other_rush": {"type": "boolean"}}}},
           "clip_id": _STR, "other_rush": {"type": "boolean"}}),
    _tool("find_files", "Chercher des fichiers sur le PC",
          "Musiques, vidéos ou photos dans Musique, Téléchargements, Vidéos, Images, Bureau, "
          "Documents (ou folder) ; query filtre le nom. Pour trouver une musique.",
          {"kind": {**_STR, "enum": ["musique", "video", "image"], "default": "musique"},
           "query": _STR, "folder": _STR,
           "limit": {"type": "integer", "minimum": 1, "maximum": 200}}, read=True),
]

# -- V0.18.6 : visuels du web, oreille, cartes, versions, publication ----------------------

TOOLS += [
    _tool("search_visuals", "Chercher des images et vidéos libres (internet)",
          "Cherche des photos ou des vidéos d'illustration LIBRES DE DROITS (Openverse, "
          "Wikimedia Commons, et Pexels / Pixabay si l'utilisateur a mis une clé) et montre "
          "une planche numérotée des vignettes : choisis en regardant. query en anglais "
          "(plus de résultats) : un lieu, un objet, une personne connue, une action. "
          "Pour illustrer ce qui est dit (B-roll), une carte, un logo. Puis add_visual.",
          {"query": _STR, "kind": {**_STR, "enum": ["photo", "video"], "default": "photo"},
           "orientation": {**_STR, "enum": ["paysage", "portrait", "carre", "tous"],
                           "description": "défaut : celle de la séquence"},
           "source": {**_STR, "enum": ["auto", "openverse", "wikimedia", "pexels", "pixabay"],
                      "default": "auto"},
           "limit": {"type": "integer", "minimum": 1, "maximum": 16, "default": 8},
           "preview": {"type": "boolean", "default": True}}, ["query"], read=True),
    _tool("add_visual", "Poser un visuel trouvé sur internet",
          "Télécharge un résultat de search_visuals (dossier « Visuels web » à côté du projet, "
          "crédit noté), l'importe et le pose à time : plein_ecran (sur une piste au-dessus, "
          "le son du plan continue dessous — le B-roll classique), incrustation (corner), "
          "fond (sur V1, décale la suite), importer (sans poser). Photo : mouvement lent "
          "(motion ken_burns). Vidéo : muette sauf keep_sound, source_start choisit le "
          "passage." + _JOB,
          {"visual_id": _STR, "time": _NUM, "duration": {**_NUM, "default": 4},
           "mode": {**_STR, "enum": ["plein_ecran", "incrustation", "fond", "importer"],
                    "default": "plein_ecran"},
           "corner": {**_STR, "enum": ["haut_droite", "haut_gauche", "bas_droite", "bas_gauche",
                                       "gauche", "droite"]},
           "motion": {**_STR, "enum": ["ken_burns", "aucun"]}, "source_start": _NUM,
           "keep_sound": {"type": "boolean"}}, ["visual_id"]),
    _tool("listen_audio", "Écouter le montage",
          "Ton oreille : Cuvio rend le son du montage (voix, musique, sons séparés, vrais "
          "niveaux) et le décrit : voix trop faible ou inégale entre les plans, musique qui "
          "couvre la voix, sons trop forts ou inaudibles, saturation, silences, et une courbe "
          "seconde par seconde. Après chaque changement de son et avant de rendre la main. "
          "Corrige avec fix_edit actions=[volumes]." + _JOB,
          {"start": _NUM, "end": _NUM}, read=True),
    _tool("fix_edit", "Corriger automatiquement",
          "Corrige ce que review_edit et listen_audio trouvent : trous (noirs refermés), "
          "bandes_noires (bars : remplir ou fond_flou), volumes (voix égalisée à −19 dBFS, "
          "musique 15 dB sous la voix ; d'après le DERNIER listen_audio), musique_sous_voix, "
          "sous_titres (affichés). Une étape d'annulation. Puis relance review_edit.",
          {"actions": {"type": "array", "items": {**_STR, "enum": [
              "trous", "bandes_noires", "volumes", "musique_sous_voix", "sous_titres"]}},
           "bars": {**_STR, "enum": ["remplir", "fond_flou"]}}),
    _tool("add_card", "Carte animée",
          "Carte plein écran animée : intertitre (« Pendant ce temps… », « 3 heures plus "
          "tard »), chapitre (label « PARTIE 2 » + titre, pose un marqueur de chapitre), "
          "liste (lines apparaissent une par une), compteur (from → to, prefix/suffix : "
          "« 0 → 1 200 km »), citation (author). background : flou (le plan dessous se "
          "floute), couleur (fond dégradé color), sombre (voile), aucun. sound_id : un son "
          "de search_sounds (whoosh) au début.",
          {"kind": {**_STR, "enum": ["intertitre", "chapitre", "liste", "compteur", "citation"]},
           "time": _NUM, "duration": _NUM, "text": _STR, "subtitle": _STR, "label": _STR,
           "number": {"type": "integer"}, "lines": {"type": "array", "items": _STR},
           "from": _NUM, "to": _NUM, "prefix": _STR, "suffix": _STR,
           "decimals": {"type": "integer"}, "author": _STR,
           "background": {**_STR, "enum": ["flou", "couleur", "sombre", "aucun"]},
           "color": {**_STR, "description": "fond (#14161c)"},
           "accent": {**_STR, "description": "couleur d'accent (#ffcc00)"},
           "text_color": _STR, "animation_in": _STR, "sound_id": _STR},
          ["kind", "time"]),
    _tool("make_version", "Autre version du montage",
          "Copie la séquence en une nouvelle (l'original ne bouge pas) au format voulu "
          "(9:16 pour Short / Reel / TikTok, 1:1, 4:5, 16:9), chaque plan agrandi pour "
          "remplir l'image ; keep=[début, fin] ne garde que ce passage (extrait court, "
          "teaser). Ensuite : reframe_subject sur les plans où la personne sort du cadre, "
          "titres et sous-titres replacés, accroche.",
          {"format": {**_STR, "default": "9:16"}, "name": _STR,
           "sequence": {**_STR, "description": "séquence à copier (défaut : l'active)"},
           "keep": {"type": "array", "items": _NUM, "minItems": 2, "maxItems": 2}}),
    _tool("translate_subtitles", "Traduire les sous-titres",
          "Nouvelle piste de sous-titres dans une autre langue, mêmes temps. Traduis TOI-MÊME "
          "(meilleur) : texts=[{id, text}] avec les id de get_transcript, tous les "
          "sous-titres (ou partial=true). Sans texts : moteur hors ligne de Cuvio." + _JOB,
          {"language": {**_STR, "description": "en, es, de, it, pt, nl…"}, "source": _STR,
           "texts": {"type": "array", "items": {"type": "object", "properties": {
               "id": _STR, "text": _STR}}}, "partial": {"type": "boolean"}}, ["language"]),
    _tool("publish_kit", "Préparer la publication",
          "Écrit à côté du projet un fichier avec titre, description, chapitres YouTube (des "
          "marqueurs ; chapters=[[temps, nom], …] les pose, sans doublon), hashtags et "
          "crédits (visuels et sons web, musique), et la miniature (thumbnail : {time, text 2-5 mots, text_color, "
          "position haut/bas/centre, box_color}) : tu la vois pour la juger.",
          {"sequence": {**_STR, "description": "séquence à publier (ouverte d'abord)"},
           "title": _STR, "description": _STR, "hashtags": {"type": "array", "items": _STR},
           "chapters": {"type": "array", "items": {"type": "array"}},
           "thumbnail": {"type": "object", "properties": {
               "time": _NUM, "text": _STR, "text_color": _STR,
               "position": {**_STR, "enum": ["haut", "bas", "centre"]}, "box_color": _STR,
               "boost": {"type": "boolean"}}}}),
    _tool("use_style", "Mes styles et profil de montage",
          "action list (les styles enregistrés de l'utilisateur), apply (name : habillage "
          "enregistré — sous-titres, style de titre, effets, voix — ou style de sous-titres), "
          "save (name : enregistre l'habillage du projet), learn (lit ses projets récents : "
          "rythme, effets, sous-titres, musique, couleur — pour monter comme lui).",
          {"action": {**_STR, "enum": ["list", "apply", "save", "learn"], "default": "list"},
           "name": _STR, "title_ids": _IDS, "clip_ids": _IDS, "title_id": _STR,
           "clip_id": _STR}),
]

# -- V0.18.8 : sons du web, aperçu en mouvement, réel automatique -------------------------

TOOLS += [
    _tool("search_audio", "Chercher des sons et musiques libres (internet)",
          "Bruitages, ambiances (kind=son, Freesound puis Openverse) ou musiques (kind=musique, "
          "Openverse/Jamendo puis Freesound) libres pour une vidéo monétisée. query en anglais "
          "(« whoosh », « crowd laughing », « lofi chill », « epic trailer »). Tu ne peux pas "
          "écouter : titre, mots-clés, durée, licence.",
          {"query": _STR, "kind": {**_STR, "enum": ["son", "musique"], "default": "son"},
           "source": {**_STR, "enum": ["auto", "freesound", "openverse"], "default": "auto"},
           "min_duration": _NUM, "max_duration": _NUM,
           "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 10}},
          ["query"], read=True),
    _tool("add_audio", "Poser un son ou une musique d'internet",
          "Télécharge un résultat de search_audio (dossier Sons web, crédit noté) et le pose : "
          "as=son (à time, volume_db, track) ou as=musique (à time, répétée jusqu'à la fin, "
          "baissée sous la voix : loop, duck, volume_db) ou importer." + _JOB,
          {"audio_id": _STR, "as": {**_STR, "enum": ["son", "musique", "importer"]},
           "time": _NUM, "volume_db": _NUM, "track": _STR, "duration": _NUM,
           "loop": {"type": "boolean"}, "duck": {"type": "boolean"},
           "fit_to_edit": {"type": "boolean"}}, ["audio_id"]),
    _tool("preview_range", "Aperçu en mouvement",
          "Un passage du montage en images serrées (frames ≤ 12 sur duration ≤ 8 s, temps sur "
          "chaque image) + ce qui s'y passe (coupes, effets, animations, titres, sons, "
          "paroles) : pour juger un zoom, une rampe de vitesse, un visuel, le rythme.",
          {"start": _NUM, "duration": {**_NUM, "default": 3},
           "frames": {"type": "integer", "minimum": 3, "maximum": 12, "default": 8},
           "width": {"type": "integer", "minimum": 120, "maximum": 480},
           "sequence": _STR}, ["start"], read=True),
    _tool("make_highlights", "Réel des meilleurs moments",
          "Nouvelle séquence (l'originale ne bouge pas) avec les meilleurs moments : chaque "
          "phrase est notée (réactions, rires, ce que tu as souligné d'un effet / son / titre, "
          "image forte si les rushs sont analysés) et les meilleures sont gardées jusqu'à "
          "duration s, dans l'ordre, au format voulu (9:16 par défaut). ranges=[[début, fin], "
          "…] = tes propres moments (temps de la séquence source).",
          {"sequence": _STR, "duration": {**_NUM, "default": 30},
           "format": {**_STR, "default": "9:16"}, "name": _STR,
           "ranges": {"type": "array", "items": {"type": "array", "items": _NUM,
                                                  "minItems": 2, "maxItems": 2}}}),
    # V1.12.0
    _tool("attention_map", "Carte d'ennui",
          "Où le spectateur risque de décrocher : blancs, plans figés, voix plate, hésitations "
          "(« euh », mots répétés), début lent ; ce qui retient (rires, réactions, effets, "
          "action) compte aussi. Rend une note sur 100 et les passages (orange / rouge) avec "
          "leur correction ; fix=rouge ou tout les corrige (coupe du blanc, faux changement de "
          "plan avec zoom alterné, zoom lent) en une étape. Les passages s'affichent aussi sous "
          "la règle de la timeline." + _JOB,
          {"fix": {**_STR, "enum": ["aucun", "rouge", "tout"], "default": "aucun"},
           "laughs": {"type": "boolean", "default": True}, "sequence": _STR}),
    _tool("copy_style", "Copier le style d'une vidéo",
          "« Monte ça comme cette vidéo » : analyse une vidéo de référence (path = fichier sur "
          "le PC) ou reprend un style déjà copié (style=nom ; list=true pour la liste), puis "
          "fait une NOUVELLE séquence avec son rythme de plans (coupes + zoom alterné), ses "
          "pauses, ses transitions, ses couleurs et le style de ses sous-titres. copy=[…] pour "
          "choisir (tighten, rhythm, transitions, colors, captions, format) ; format=true pour "
          "prendre aussi son format." + _JOB,
          {"path": _STR, "style": _STR, "list": {"type": "boolean"}, "name": _STR,
           "copy": {"type": "array", "items": {**_STR, "enum": [
               "tighten", "rhythm", "transitions", "colors", "captions", "format"]}},
           "format": {"type": "boolean"}}),
]

for _item in TOOLS:
    _item.setdefault("annotations", {"readOnlyHint": True, "openWorldHint": False})
    if _item["name"] in ("search_visuals", "add_visual", "search_audio", "add_audio"):
        _item["annotations"]["openWorldHint"] = True


# -- pont vers Cuvio -----------------------------------------------------------------


def bridge_file() -> Path:
    explicit = os.environ.get("CUVIO_BRIDGE_FILE")
    if explicit:
        return Path(explicit)
    local = os.environ.get("LOCALAPPDATA")
    root = Path(local) if local else Path.home() / ".cuvio"
    return root / "Cuvio" / "claude-bridge.json"


NOT_RUNNING = (
    "Cuvio ne répond pas. Demande à l'utilisateur d'ouvrir Cuvio et de cocher "
    "« Autoriser Claude à piloter Cuvio » dans le menu Claude."
)


class BridgeError(Exception):
    pass


def call_cuvio(method: str, params: dict, *, timeout: float = TIMEOUT_S) -> dict:
    """Envoie une demande à Cuvio et renvoie sa réponse (``{"ok": …}``)."""

    try:
        info = json.loads(bridge_file().read_text(encoding="utf-8"))
        port, token = int(info["port"]), str(info["token"])
    except (OSError, ValueError, KeyError, TypeError):
        raise BridgeError(NOT_RUNNING) from None
    request = {"protocol": BRIDGE_PROTOCOL, "token": token, "method": method,
               "params": params, "client": _STATE.get("client", "")}
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.settimeout(timeout)
            sock.sendall(json.dumps(request, ensure_ascii=False).encode("utf-8") + b"\n")
            chunks = []
            while True:
                chunk = sock.recv(1 << 16)
                if not chunk:
                    break
                chunks.append(chunk)
                if chunk.endswith(b"\n"):
                    break
    except socket.timeout:
        raise BridgeError("Cuvio n'a pas répondu à temps (il est peut-être occupé).") from None
    except OSError:
        raise BridgeError(NOT_RUNNING) from None
    try:
        return json.loads(b"".join(chunks).decode("utf-8"))
    except ValueError:
        raise BridgeError("Réponse illisible de Cuvio.") from None


def run_tool(name: str, arguments: dict) -> dict:
    """Résultat MCP d'un outil (``content`` + ``isError``)."""

    if not name or name.startswith("_"):
        return _error(f"Outil inconnu : {name}")
    try:
        answer = call_cuvio(name, arguments or {})
    except BridgeError as exc:
        return _error(str(exc))
    if not answer.get("ok"):
        return _error(str(answer.get("error") or "Erreur dans Cuvio."))
    content = []
    for item in answer.get("content") or []:
        if item.get("type") == "image":
            content.append({"type": "image", "data": item["data"],
                            "mimeType": item.get("mimeType", "image/png")})
        else:
            content.append({"type": "text", "text": str(item.get("text", ""))})
    if "data" in answer:
        content.insert(0, {"type": "text", "text": json.dumps(
            answer["data"], ensure_ascii=False, indent=1)})
    return {"content": content or [{"type": "text", "text": "OK"}], "isError": False}


def _error(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": True}


# -- protocole MCP (JSON-RPC 2.0 sur l'entrée et la sortie standard) -------------------


def handle(message: dict) -> dict | None:
    method = message.get("method")
    ident = message.get("id")
    if ident is None:          # notification (initialized, cancelled…) : pas de réponse
        return None
    params = message.get("params") or {}
    if method == "initialize":
        asked = str(params.get("protocolVersion") or "")
        client = params.get("clientInfo") or {}
        if isinstance(client, dict):          # V0.23.3 : Claude, ChatGPT ou Codex
            _STATE["client"] = str(client.get("name") or "")[:60]
        return _result(ident, {
            "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[1],
            "capabilities": {"tools": {"listChanged": True}},
            "serverInfo": {"name": "cuvio", "title": "Cuvio", "version": SERVER_VERSION},
            "instructions": current_tools()[1],
        })
    if method == "ping":
        return _result(ident, {})
    if method == "tools/list":
        tools = current_tools()[0]
        _STATE["sent"] = _signature(tools)
        return _result(ident, {"tools": tools})
    if method == "tools/call":
        return _result(ident, run_tool(str(params.get("name") or ""),
                                       params.get("arguments") or {}))
    if method in ("resources/list", "prompts/list"):
        key = "resources" if method == "resources/list" else "prompts"
        return _result(ident, {key: []})
    return {"jsonrpc": "2.0", "id": ident,
            "error": {"code": -32601, "message": f"Méthode inconnue : {method}"}}


_STATE: dict = {"sent": ""}


def current_tools() -> tuple[list[dict], str]:
    """Les outils et la consigne de la version de Cuvio ouverte (sinon ceux de ce
    fichier) : une nouvelle version de Cuvio n'oblige pas à réinstaller."""

    try:
        answer = call_cuvio("__tools__", {}, timeout=5)
    except BridgeError:
        return TOOLS, INSTRUCTIONS
    tools = answer.get("tools") if answer.get("ok") else None
    if not isinstance(tools, list) or not tools:
        return TOOLS, INSTRUCTIONS
    return tools, str(answer.get("instructions") or INSTRUCTIONS)


def _signature(tools: list[dict]) -> str:
    return hashlib.sha1(json.dumps(tools, sort_keys=True).encode("utf-8")).hexdigest()


def _result(ident, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": ident, "result": result}


def serve(stdin=None, stdout=None, *, poll_s: float = POLL_S) -> None:
    stdin = stdin or sys.stdin.buffer
    stdout = stdout or sys.stdout.buffer
    lock = threading.Lock()
    stop = threading.Event()

    def send(message: dict) -> None:
        with lock:
            stdout.write(json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n")
            stdout.flush()

    def watch() -> None:
        # Cuvio ouvert après Claude, ou mis à jour : Claude relit la liste.
        while not stop.wait(poll_s):
            if not _STATE["sent"]:
                continue
            try:
                tools = current_tools()[0]
            except Exception:  # noqa: BLE001
                continue
            signature = _signature(tools)
            if signature != _STATE["sent"]:
                _STATE["sent"] = signature
                try:
                    send({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
                except (OSError, ValueError):
                    return

    if poll_s > 0:
        threading.Thread(target=watch, name="cuvio-tools", daemon=True).start()
    try:
        _serve_lines(stdin, send)
    finally:
        stop.set()


def _serve_lines(stdin, send) -> None:
    for raw in stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            message = json.loads(line.decode("utf-8") if isinstance(line, bytes) else line)
        except ValueError:
            reply = {"jsonrpc": "2.0", "id": None,
                     "error": {"code": -32700, "message": "JSON illisible"}}
        else:
            if isinstance(message, list):        # lot JSON-RPC (anciens clients)
                replies = [r for r in (handle(m) for m in message if isinstance(m, dict)) if r]
                reply = replies or None
            elif isinstance(message, dict):
                try:
                    reply = handle(message)
                except Exception as exc:  # noqa: BLE001 - le connecteur ne doit jamais tomber
                    reply = {"jsonrpc": "2.0", "id": message.get("id"),
                             "error": {"code": -32603, "message": str(exc)}}
            else:
                reply = None
        if reply is None:
            continue
        send(reply)


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split(".") if part.isdigit())


def newer_copy(here: Path | None = None) -> Path | None:
    """La copie tenue à jour par Cuvio, si elle est plus récente que ce fichier."""

    here = (here or Path(__file__)).resolve()
    local = os.environ.get("LOCALAPPDATA")
    root = Path(local) if local else Path.home() / ".cuvio"
    fresh = root / "Cuvio" / "Claude" / "mcp_server.py"
    try:
        if not fresh.is_file() or fresh.resolve() == here:
            return None
        for line in fresh.read_text(encoding="utf-8").splitlines():
            if line.startswith("SERVER_VERSION = "):
                version = line.split("=", 1)[1].strip().strip("\"'")
                return fresh if _version(version) > _version(SERVER_VERSION) else None
    except OSError:
        return None
    return None


if __name__ == "__main__":
    _fresh = newer_copy()
    if _fresh is not None:
        import runpy

        runpy.run_path(str(_fresh), run_name="__main__")
    else:
        serve()
