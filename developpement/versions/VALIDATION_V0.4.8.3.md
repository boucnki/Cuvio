# Validation CutDeck V0.4.8.3 — transcription rapide + 17 styles

## Transcription (priorité)

Mesure sur le diagnostic utilisateur (clip de 5 s, processeur, large-v3) :
69 s de chargement du modèle + 49 s de décodage (≈ 10 fois plus lent que
l’audio).

- Modèle par défaut **Whisper large-v3-turbo** (même encodeur que large-v3,
  4 couches de décodeur au lieu de 32) : décodage plusieurs fois plus rapide,
  qualité très proche en français. « Précision maximale » garde large-v3.
- Recherche allégée : beam 5 (au lieu de 8), patience 1.0, sans relecture
  du texte précédent (plus rapide, évite les boucles de répétition).
- Modèle préchargé en arrière-plan à l’ouverture de la fenêtre Sous-titres
  (s’il est déjà téléchargé) et gardé en mémoire pour toute la session.
- Carte NVIDIA utilisée automatiquement si CTranslate2 la voit ; si les
  bibliothèques CUDA manquent, bascule automatique sur le processeur, même en
  plein décodage.
- Tous les cœurs du processeur ; traitement par lots au-delà de 90 s d’audio.
- Diagnostic : durée de chargement, durée de décodage, vitesse « × temps réel »,
  appareil utilisé ; estimation du temps restant dans la barre de progression.

Le modèle turbo (~1,6 Go) est téléchargé une seule fois au premier usage.

## 17 styles

- Catalogue `core/subtitle_styles.py` d’après les références Typulse
  (docs/SOUS_TITRES_STYLES.md) : Clean, Block, Marker, Karaoke, Emphasis,
  Typewriter, Arch, Slant, Comic, Kinetic Blur, RGB Glitch, Black & White,
  Slide, Spin, Social Pop, Creator Impact, Speed Italic.
- Galerie à vignettes rendues par le vrai moteur de titres, dans la fenêtre
  Sous-titres et dans l’inspecteur ; un clic = une étape d’annulation et
  active l’affichage ; réglage « Taille du texte ».
- 10 familles de polices libres ajoutées (Poppins, Heebo, Montserrat, Anton,
  Barlow Condensed, Raleway, Permanent Marker, Sofia Sans Extra Condensed,
  Bangers, Unbounded) en remplacement des polices commerciales de Typulse.
- Animations et effets mot à mot (surlignage Karaoke, mot jaune Emphasis,
  machine à écrire…) : V0.4.8.4 ; leurs couleurs sont déjà mémorisées.

## Correctifs

- Rendu des sous-titres : contour, ombre, marges du cartouche, relief, lueur
  suivent maintenant la résolution comme la taille du texte (avant : trop
  épais en basse résolution, trop fins en 4K).
- Timeline : la molette sur la colonne des pistes fait défiler la timeline au
  lieu de décaler les en-têtes.

## Tests

199 tests réussis (9 nouveaux : `tests/test_subtitle_styles_v0483.py`).
