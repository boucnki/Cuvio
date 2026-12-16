"""V0.17.1 : sons Kenney (CC0) choisis pour le pack Cuvio.

Kenney (www.kenney.nl) publie ses packs sous licence CC0 : on peut les
redistribuer. Les packs se téléchargent gratuitement sur kenney.nl ; on les
décompresse dans un dossier (un sous-dossier par pack, nommé comme le zip sans
« kenney_ »), puis :

    python developpement/dev/generer_pack_sons.py --kenney <dossier>

Chaque son retenu est remis au même niveau que les autres, coupé de ses
silences, converti en .ogg 48 kHz stéréo et ajouté au catalogue.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np

SR = 48_000

# (motif de fichier, nombre gardé, clé, titre, catégorie, étiquettes, niveau RMS dB)
# Le titre peut contenir {n} (numéro de variante, ajouté sinon quand il y en a plusieurs).
SELECTION: list[tuple[str, int, str, str, str, list[str], float]] = [
    # -- Impacts & coups -------------------------------------------------------------
    ("impact-sounds/**/impactPunch_heavy_*.ogg", 3, "coup-poing-fort", "Coup de poing fort",
     "impacts", ["punch", "frapper", "bagarre", "combat", "coup", "baston", "fight"], -12),
    ("impact-sounds/**/impactPunch_medium_*.ogg", 2, "coup-poing", "Coup de poing",
     "impacts", ["punch", "frapper", "bagarre", "coup", "fight"], -13),
    ("impact-sounds/**/impactSoft_heavy_*.ogg", 2, "choc-sourd-fort", "Choc sourd (fort)",
     "impacts", ["thud", "choc", "tomber", "sourd", "chute", "coussin"], -13),
    ("impact-sounds/**/impactSoft_medium_*.ogg", 2, "choc-sourd", "Choc sourd",
     "impacts", ["thud", "choc", "sourd", "poser"], -14),
    ("impact-sounds/**/impactGeneric_light_*.ogg", 2, "petit-choc", "Petit choc",
     "impacts", ["choc", "toc", "tap", "leger", "impact"], -16),
    ("impact-sounds/**/impactMetal_heavy_*.ogg", 2, "metal-fort", "Métal (coup fort)",
     "impacts", ["metal", "clang", "fer", "tuyau", "impact"], -13),
    ("impact-sounds/**/impactMetal_medium_*.ogg", 1, "metal", "Métal (coup)",
     "impacts", ["metal", "clang", "fer", "impact"], -14),
    ("impact-sounds/**/impactMetal_light_*.ogg", 1, "metal-leger", "Métal (petit coup)",
     "impacts", ["metal", "ting", "fer", "leger"], -16),
    ("impact-sounds/**/impactBell_heavy_*.ogg", 2, "cloche-coup", "Cloche frappée",
     "impacts", ["cloche", "bell", "dong", "gong", "metal"], -14),
    ("impact-sounds/**/impactGlass_heavy_*.ogg", 2, "verre-fort", "Verre (coup fort)",
     "impacts", ["verre", "glass", "vitre", "casse", "choc"], -14),
    ("impact-sounds/**/impactGlass_medium_*.ogg", 1, "verre", "Verre (coup)",
     "impacts", ["verre", "glass", "tinte"], -15),
    ("impact-sounds/**/impactGlass_light_*.ogg", 1, "verre-leger", "Verre (tintement)",
     "impacts", ["verre", "glass", "tinte", "trinquer"], -17),
    ("impact-sounds/**/impactWood_heavy_*.ogg", 2, "bois-fort", "Bois (coup fort)",
     "impacts", ["bois", "wood", "toc", "porte", "frapper"], -13),
    ("impact-sounds/**/impactWood_medium_*.ogg", 1, "bois", "Bois (coup)",
     "impacts", ["bois", "wood", "toc"], -14),
    ("impact-sounds/**/impactWood_light_*.ogg", 1, "bois-leger", "Bois (petit coup)",
     "impacts", ["bois", "wood", "toc", "toquer"], -16),
    ("impact-sounds/**/impactPlank_medium_*.ogg", 2, "planche", "Planche",
     "impacts", ["planche", "bois", "plank", "poser"], -14),
    ("impact-sounds/**/impactPlate_heavy_*.ogg", 1, "plaque-fort", "Plaque métallique (fort)",
     "impacts", ["plaque", "metal", "armure", "clang"], -14),
    ("impact-sounds/**/impactPlate_medium_*.ogg", 1, "plaque", "Plaque métallique",
     "impacts", ["plaque", "metal", "armure"], -15),
    ("impact-sounds/**/impactTin_medium_*.ogg", 2, "conserve", "Boîte de conserve",
     "impacts", ["conserve", "boite", "tin", "canette", "metal"], -15),
    ("impact-sounds/**/impactMining_*.ogg", 2, "pioche", "Pioche",
     "impacts", ["pioche", "miner", "roche", "pierre", "creuser"], -14),
    # -- Bruitages : pas, portes, machines ---------------------------------------------
    ("impact-sounds/**/footstep_concrete_*.ogg", 2, "pas-beton", "Pas sur béton",
     "bruitages", ["pas", "marcher", "footstep", "beton", "trottoir"], -17),
    ("impact-sounds/**/footstep_wood_*.ogg", 2, "pas-bois", "Pas sur parquet",
     "bruitages", ["pas", "marcher", "footstep", "parquet", "bois"], -17),
    ("impact-sounds/**/footstep_grass_*.ogg", 2, "pas-herbe", "Pas dans l'herbe",
     "bruitages", ["pas", "marcher", "footstep", "herbe", "jardin"], -17),
    ("impact-sounds/**/footstep_snow_*.ogg", 2, "pas-neige", "Pas dans la neige",
     "bruitages", ["pas", "marcher", "footstep", "neige", "hiver"], -17),
    ("impact-sounds/**/footstep_carpet_*.ogg", 2, "pas-moquette", "Pas sur moquette",
     "bruitages", ["pas", "marcher", "footstep", "moquette", "tapis"], -18),
    ("sci-fi-sounds/**/doorOpen_*.ogg", 2, "porte-scifi-ouvre", "Porte automatique (ouverture)",
     "bruitages", ["porte", "door", "ouvrir", "science fiction", "vaisseau"], -15),
    ("sci-fi-sounds/**/doorClose_*.ogg", 2, "porte-scifi-ferme", "Porte automatique (fermeture)",
     "bruitages", ["porte", "door", "fermer", "science fiction", "vaisseau"], -15),
    ("sci-fi-sounds/**/computerNoise_*.ogg", 2, "ordinateur", "Ordinateur qui calcule",
     "bruitages", ["ordinateur", "computer", "calcul", "bips", "hacker", "machine"], -17),
    ("sci-fi-sounds/**/forceField_*.ogg", 2, "champ-force", "Champ de force",
     "bruitages", ["champ de force", "bouclier", "energie", "science fiction", "magie"], -16),
    ("sci-fi-sounds/**/slime_*.ogg", 2, "slime", "Slime (gluant)",
     "bruitages", ["slime", "gluant", "visqueux", "degoutant", "squish"], -15),
    ("sci-fi-sounds/**/engineCircular_*.ogg", 1, "moteur", "Moteur qui tourne",
     "bruitages", ["moteur", "engine", "machine", "tourner"], -17),
    ("sci-fi-sounds/**/spaceEngineLarge_*.ogg", 1, "vaisseau-moteur", "Moteur de vaisseau",
     "bruitages", ["vaisseau", "moteur", "espace", "space", "science fiction"], -17),
    ("sci-fi-sounds/**/thrusterFire_*.ogg", 2, "propulseur", "Propulseur",
     "bruitages", ["propulseur", "fusee", "reacteur", "decollage", "space"], -15),
    # -- Explosions & lasers --------------------------------------------------------
    ("sci-fi-sounds/**/explosionCrunch_*.ogg", 3, "explosion", "Explosion",
     "impacts", ["explosion", "boum", "kaboom", "bombe", "detruit"], -12),
    ("sci-fi-sounds/**/lowFrequency_explosion_*.ogg", 2, "explosion-grave", "Explosion grave",
     "impacts", ["explosion", "boom", "grave", "basse", "cinema"], -12),
    ("sci-fi-sounds/**/laserLarge_*.ogg", 2, "laser-gros", "Gros laser",
     "jeux", ["laser", "tir", "pew", "science fiction", "blaster"], -14),
    ("sci-fi-sounds/**/laserSmall_*.ogg", 2, "laser-petit", "Petit laser",
     "jeux", ["laser", "tir", "pew", "science fiction"], -15),
    ("sci-fi-sounds/**/laserRetro_*.ogg", 2, "laser-retro", "Laser rétro",
     "jeux", ["laser", "retro", "8-bit", "arcade", "tir"], -15),
    # -- Jeux vidéo & 8-bit ---------------------------------------------------------
    ("digital-audio/**/powerUp*.ogg", 5, "bonus", "Bonus (power-up)",
     "jeux", ["power up", "bonus", "8-bit", "niveau", "level up", "jeu video", "retro"], -16),
    ("digital-audio/**/laser*.ogg", 4, "laser-8bit", "Laser 8-bit",
     "jeux", ["laser", "8-bit", "tir", "pew", "jeu video", "retro"], -16),
    ("digital-audio/**/zap*.ogg", 3, "zap", "Zap",
     "jeux", ["zap", "electrique", "8-bit", "jeu video"], -16),
    ("digital-audio/**/phaseJump*.ogg", 3, "saut-8bit", "Saut 8-bit",
     "jeux", ["saut", "jump", "8-bit", "jeu video", "retro", "arcade"], -16),
    ("digital-audio/**/phaserUp*.ogg", 3, "montee-8bit", "Montée 8-bit",
     "jeux", ["montee", "monter", "8-bit", "jeu video", "phaser"], -16),
    ("digital-audio/**/phaserDown*.ogg", 2, "descente-8bit", "Descente 8-bit",
     "jeux", ["descente", "tomber", "perdu", "8-bit", "jeu video", "phaser"], -16),
    ("digital-audio/**/pepSound*.ogg", 3, "pep", "Petit bip joyeux",
     "jeux", ["bip", "joyeux", "8-bit", "valide", "jeu video"], -17),
    ("digital-audio/**/threeTone*.ogg", 2, "trois-notes", "Trois notes",
     "jeux", ["notes", "bip", "8-bit", "alerte", "jeu video"], -17),
    ("digital-audio/**/twoTone*.ogg", 2, "deux-notes", "Deux notes",
     "jeux", ["notes", "bip", "8-bit", "jeu video"], -17),
    ("digital-audio/**/spaceTrash*.ogg", 2, "debris", "Débris 8-bit",
     "jeux", ["debris", "explosion", "8-bit", "jeu video", "casse"], -16),
    ("digital-audio/**/lowRandom.ogg", 1, "robot", "Robot qui parle",
     "jeux", ["robot", "8-bit", "bips", "ordinateur", "parler"], -17),
    # -- Interface & clics ------------------------------------------------------------
    ("interface-sounds/**/click_*.ogg", 3, "clic", "Clic",
     "interface", ["clic", "click", "bouton", "souris"], -20),
    ("ui-audio/**/mouseclick1.ogg", 1, "clic-souris", "Clic de souris",
     "interface", ["clic", "souris", "mouse", "click"], -20),
    ("interface-sounds/**/confirmation_*.ogg", 3, "confirmation", "Confirmation",
     "interface", ["valide", "ok", "succes", "confirmation", "correct", "ding"], -18),
    ("interface-sounds/**/error_*.ogg", 4, "erreur", "Erreur",
     "interface", ["erreur", "error", "refus", "non", "faux", "probleme"], -18),
    ("interface-sounds/**/question_*.ogg", 2, "question", "Question",
     "interface", ["question", "hein", "interrogation", "doute"], -18),
    ("interface-sounds/**/select_*.ogg", 3, "selection", "Sélection",
     "interface", ["selection", "choisir", "bouton", "menu"], -19),
    ("interface-sounds/**/open_*.ogg", 2, "ouvrir", "Ouverture de menu",
     "interface", ["ouvrir", "menu", "fenetre", "apparition"], -19),
    ("interface-sounds/**/close_*.ogg", 2, "fermer", "Fermeture de menu",
     "interface", ["fermer", "menu", "fenetre", "disparition"], -19),
    ("interface-sounds/**/maximize_*.ogg", 3, "agrandir", "Agrandir",
     "interface", ["agrandir", "zoom", "apparition", "pop", "monter"], -19),
    ("interface-sounds/**/minimize_*.ogg", 3, "reduire", "Réduire",
     "interface", ["reduire", "dezoom", "disparition", "descendre"], -19),
    ("interface-sounds/**/drop_*.ogg", 2, "goutte", "Goutte / pop",
     "interface", ["goutte", "drop", "pop", "eau", "poser"], -18),
    ("interface-sounds/**/glass_*.ogg", 3, "tintement", "Tintement",
     "interface", ["tintement", "verre", "ding", "notification", "cristal"], -19),
    ("interface-sounds/**/glitch_*.ogg", 3, "glitch", "Glitch",
     "interface", ["glitch", "bug", "numerique", "erreur", "transition"], -17),
    ("interface-sounds/**/scratch_*.ogg", 2, "gratte", "Grattement",
     "interface", ["gratter", "scratch", "papier", "ecrire"], -18),
    ("interface-sounds/**/scroll_*.ogg", 2, "defiler", "Défilement",
     "interface", ["defiler", "scroll", "liste", "roue"], -19),
    ("interface-sounds/**/switch_*.ogg", 2, "interrupteur", "Interrupteur",
     "interface", ["interrupteur", "switch", "lumiere", "allumer"], -19),
    ("interface-sounds/**/toggle_*.ogg", 2, "bascule", "Bascule",
     "interface", ["bascule", "toggle", "activer", "bouton"], -19),
    ("interface-sounds/**/tick_*.ogg", 2, "tic", "Tic",
     "interface", ["tic", "tick", "horloge", "compteur"], -20),
    ("interface-sounds/**/pluck_*.ogg", 2, "pincement", "Pincement",
     "interface", ["pincement", "pluck", "corde", "pop"], -19),
    ("interface-sounds/**/bong_*.ogg", 1, "bong", "Bong",
     "interface", ["bong", "notification", "annonce", "cloche"], -18),
    ("interface-sounds/**/back_*.ogg", 2, "retour", "Retour",
     "interface", ["retour", "back", "annuler", "menu"], -19),
    ("ui-audio/**/rollover*.ogg", 3, "survol", "Survol de bouton",
     "interface", ["survol", "hover", "bouton", "menu"], -20),
    # -- Jingles ----------------------------------------------------------------------
    ("music-jingles/**/jingles_NES*.ogg", 8, "jingle-8bit", "Jingle 8-bit",
     "jingles", ["jingle", "8-bit", "retro", "victoire", "niveau", "jeu video"], -16),
    ("music-jingles/**/jingles_SAX*.ogg", 6, "jingle-sax", "Jingle saxophone",
     "jingles", ["jingle", "saxophone", "jazz", "drole", "comique"], -16),
    ("music-jingles/**/jingles_PIZZI*.ogg", 6, "jingle-pizzicato", "Jingle pizzicato",
     "jingles", ["jingle", "pizzicato", "violon", "cartoon", "comique", "malicieux"], -16),
    ("music-jingles/**/jingles_STEEL*.ogg", 5, "jingle-steel", "Jingle steel drum",
     "jingles", ["jingle", "steel drum", "ete", "plage", "joyeux"], -16),
    ("music-jingles/**/jingles_HIT*.ogg", 6, "jingle-orchestre", "Jingle orchestre",
     "jingles", ["jingle", "orchestre", "hit", "dramatique", "annonce"], -15),
]

# Voix (pack Voiceover) : phrase → titre ; les deux voix (homme, femme).
VOICES = {
    "congratulations": "Congratulations", "correct": "Correct", "final_round": "Final round",
    "game_over": "Game over", "go": "Go !", "hurry_up": "Hurry up", "its_a_tie": "It's a tie",
    "level_up": "Level up", "mission_completed": "Mission completed",
    "mission_failed": "Mission failed", "new_highscore": "New highscore",
    "objective_achieved": "Objective achieved", "power_up": "Power up", "ready": "Ready",
    "round": "Round", "set": "Set", "time_over": "Time over", "wrong": "Wrong",
    "you_lose": "You lose", "you_win": "You win", "war_fire_in_the_hole": "Fire in the hole",
    "war_go_go_go": "Go go go", "war_look_out": "Look out", "war_medic": "Medic !",
    "war_cover_me": "Cover me", "war_get_down": "Get down", "war_sniper": "Sniper !",
    "war_target_destroyed": "Target destroyed", "war_watch_my_back": "Watch my back",
    "1": "One", "2": "Two", "3": "Three",
}
VOICE_TAGS = {"go": ["depart", "partez"], "game_over": ["perdu", "fin"], "you_win": ["victoire", "gagne"],
              "you_lose": ["perdu", "defaite"], "correct": ["juste", "bonne reponse"],
              "wrong": ["faux", "mauvaise reponse"], "1": ["un", "compte a rebours"],
              "2": ["deux", "compte a rebours"], "3": ["trois", "compte a rebours"]}


def decode(path: Path) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "f32le", "-ac", "2",
                          "-ar", str(SR), "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.float32).reshape(-1, 2).T.astype(np.float64)


def kenney_items(root: Path) -> list[dict]:
    """Sons retenus : clé, titre, catégorie, étiquettes, niveau, fichier source."""

    items: list[dict] = []
    for pattern, count, key, title, category, tags, level in SELECTION:
        files = sorted(root.glob(pattern))
        files = [f for f in files if "Preview" not in f.name]
        if not files:
            raise FileNotFoundError(f"Kenney : rien pour {pattern}")
        picked = files[:count] if count >= len(files) else [
            files[round(i * (len(files) - 1) / max(1, count - 1))] for i in range(count)]
        for number, source in enumerate(picked, start=1):
            several = len(picked) > 1
            items.append({
                "key": f"kenney-{key}" + (f"-{number}" if several else ""),
                "title": title + (f" {number}" if several else ""),
                "category": category, "tags": tags, "level": level, "source": source,
            })
    for voice, label in (("Male", "voix d'homme"), ("Female", "voix de femme")):
        for stem, title in VOICES.items():
            source = root / "voiceover-pack" / voice / f"{stem}.ogg"
            if not source.is_file():
                continue
            items.append({
                "key": f"kenney-voix-{stem.replace('_', '-')}-{voice.lower()}",
                "title": f"« {title} » ({label})",
                "category": "voix",
                "tags": ["voix", "annonce", "anglais", "jeu video", "commentateur",
                         *stem.replace("war_", "").split("_"), *VOICE_TAGS.get(stem, [])],
                "level": -16, "source": source,
            })
    return items


__all__ = ["SELECTION", "VOICES", "decode", "kenney_items"]
