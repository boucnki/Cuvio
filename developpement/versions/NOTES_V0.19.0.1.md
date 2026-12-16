# CutDeck V0.19.0.1 — Correctif : les fichiers .aif / .aiff s'importent

Retour de test : CutDeck ne « reconnaissait pas » les .aif (le mixage du concert Blackmagic). Le sélecteur de fichiers d'Importer des médias ne les listait pas ; l'import lui-même (ffprobe), la forme d'onde et le calage multicam les géraient déjà (vérifié sur un AIFF 24 bits big-endian).
- Importer des médias : filtres **Médias / Vidéos / Sons / Images / Tous les fichiers**, avec en plus .aif, .aiff, .opus, .wma, .ts, .mpg, .mpeg, .wmv, .3gp, .mxf.
- Choisir une musique : .aif, .aiff, .opus, .wma ajoutés.
- Claude (import_media, find_files, recherches de fichiers) : .aif et .aiff reconnus.

---

# CutDeck V0.19.0 — Multicam : caméras calées par le son, changement d'angle

La V0.18 (pilotage par Claude) est close. La V0.19 apporte le multicam : une interview filmée à deux caméras (plan large, plan serré), une caméra par personne, avec ou sans micro à part.

## Créer une séquence multicam
- Séquence › **Créer une séquence multicam…** (ou clic droit dans l'onglet Médias, après avoir sélectionné les fichiers).
- **Caler par le son** : CutDeck écoute chaque caméra et chaque micro et trouve leur décalage (au quart de milliseconde près). Chaque calage est marqué ✔ sûr ou ⚠ à vérifier (média sans son, sons trop différents) ; le décalage se corrige à la main (± 0,04 s = une image).
- Choisis le **son principal** (un micro à part de préférence), éventuellement les autres micros sur A2 / A3 (un micro-cravate par personne), et l'**angle de départ**.
- La séquence est créée : un plan par caméra sur V1 (l'angle de départ là où il filme, sinon une autre caméra : jamais de noir), le son choisi en continu dessous ; le son des caméras est coupé. Un seul Ctrl+Z.

## Changer d'angle
- **Touches 1 à 9** : la suite passe sur cet angle à la tête de lecture. **En lecture**, comme dans Premiere : tu appuies au fil de la vidéo, les changements s'appliquent à l'arrêt (une seule étape d'annulation).
- **Vue des angles** (Séquence › Vue des angles) : une vignette par caméra à la tête de lecture, celle qui est à l'image encadrée ; un clic = changer d'angle.
- Clic droit sur un plan › **Angle multicam** : passer tout le plan sur un autre angle.
- Si une caméra ne filme pas tout le passage, CutDeck le dit (ou garde l'autre angle pour la fin).

## Claude
- `create_multicam` (cale et crée la séquence) et `switch_angle` (changements d'angle à des temps donnés).

À venir : V0.19.1, le montage automatique selon qui parle ; V0.19.2, le « faux multicam » avec une seule caméra et les retouches.

Après installation : relancer INSTALLER_CLAUDE.bat, redémarrer Claude Desktop et ouvrir une nouvelle conversation (nouveaux outils).
