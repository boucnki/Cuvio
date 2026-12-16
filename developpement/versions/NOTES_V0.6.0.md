# CutDeck V0.6.0 — exports riches

Première étape de la feuille de route 2.0 : la fenêtre d'export passe de « rapide ou
lent » à de vrais choix, en restant simple (un préréglage suffit).

## Nouveau
- **Le fichier se choisit dans la fenêtre d'export** (Ctrl+E). Son extension suit le
  format choisi. CutDeck retient le dernier dossier et le dernier préréglage.
- **12 préréglages** : Comme le projet (recommandé), YouTube 1080p, YouTube 4K,
  TikTok / Reels / Shorts 9:16, Instagram carré, Discord (10 Mo max), Archive H.265,
  ProRes 422 HQ, DNxHR HQ, GIF animé, MP3, WAV.
- **Qualité** : curseur Léger / Équilibré / Haute / Maximale, et **taille estimée** du
  fichier avant de lancer (exacte pour Discord, WAV ; « ≈ » sinon).
- **Carte graphique** : H.264 et H.265 encodés par la carte (NVENC sur ta GTX 1650) quand
  elle fonctionne vraiment (CutDeck la teste au premier export). Si elle refuse pendant
  l'export, le processeur reprend tout seul.
- **Changer de forme** : un montage horizontal exporté en 9:16 ou 1:1 est placé sur un
  **fond flou** (ou bandes noires, ou recadré au centre, dans Réglages avancés).
- **Partie à exporter** : tout le montage, les clips sélectionnés, ou de tel temps à tel
  temps. Le fichier .srt/.vtt suit la partie exportée.
- **Réglages avancés** (repliés) : codec, format (MP4, MOV, MKV), encodage carte / processeur,
  résolution (480p à 4K), images/s (24 à 60), cadrage si la forme change.
- Fin d'export : bouton **Ouvrir le dossier**.

## À savoir
- En 9:16 depuis un montage horizontal, l'image (et les sous-titres) gardent leur taille
  dans la bande centrale. Le recadrage intelligent qui suit le visage arrive en V0.8.
- La file d'attente et l'export de plusieurs formats en un clic arrivent en V0.6.1.

## Diagnostic
Le diagnostic contient les encodeurs trouvés (`export_encoders`), les réglages de chaque
export (`export_start`) et un éventuel passage au processeur (`export_hardware_fallback`).

## Recette
`developpement/recette/recette_exports.py` : chaque préréglage exporté pour de vrai,
montage horizontal et vertical, entier et partiel, avec et sans keyframes (taille de
l'image, durée, codecs, son, limite de 10 Mo vérifiés). Repli processeur testé.

Validation : 357 tests réussis + recette des exports.
