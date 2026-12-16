# CutDeck V0.4.9.8 — stabilisation des sous-titres

Version de consolidation : aucune nouveauté visible, une **recette automatique complète**
des sous-titres a été passée et tout ce qui cassait a été corrigé.

## Recette passée
- **29 styles × 4 formats** (vertical 1080×1920 à 30 i/s, horizontal 1920×1080 à 25 i/s,
  720p à 60 i/s, vertical 4K à 24 i/s) × **8 cas** : phrase normale, SRT importé sans
  minutage, sous-titre éclair, phrase très longue, mot très large, mots clés marqués,
  ponctuation / accents, un seul mot → ≈ 750 combinaisons rendues (les 8 cas en vertical
  et horizontal, 5 cas en 720p 60 i/s et en vertical 4K).
- **Export = lecteur** vérifié image par image sur une vraie vidéo exportée, pour les 29
  styles : identique.
- **Gros projet** : 3 000 sous-titres (≈ 1 h 30 de vidéo).
- **Textes au hasard** : émojis, étoiles seules, retours à la ligne, minutages faux ou nuls,
  sous-titres qui se chevauchent → aucune erreur.
- Sauvegarde / rechargement du projet, police manquante → remplacée par Inter.
- Les scripts sont livrés dans `developpement/recette/`.

## Corrigé
- **Phrases longues** (mode « Auto (phrases) », 12 mots et plus) : Bubble ou Rétro 3D
  produisaient jusqu'à **48 images** pour un seul sous-titre (risque de lag). Chaque
  sous-titre a maintenant un **budget de 24 images** : au-delà, les animations deviennent
  plus courtes (2 étapes), puis instantanées mot à mot. Les sous-titres courts gardent
  leur animation complète.
- **Pile** (et tout texte très long) **sortait de l'image** : le sous-titre est maintenant
  réduit jusqu'à tenir dans le cadre autour de sa position.
- **Gros projets** : la détection des sous-titres enchaînés (0.4.9.7) recalculait toute la
  liste pour chaque image de sous-titre — préparation de l'export **2,5× plus lente** sur
  3 000 sous-titres. Corrigé (15,9 s → 6,5 s) ; préchargement du lecteur 3× plus rapide.
- **Changement de style pendant la lecture** : le lecteur pouvait réafficher un instant
  l'ancien style le temps que le nouveau soit prêt. Corrigé.
- **Diagnostic** : nouvelle ligne « Sous-titres en lecture » dans la section Fluidité —
  nombre d'images de sous-titres affichées et nombre **pas prêtes à temps**.

## À tester sous Windows
1. Ton projet habituel : transcrire, essayer 3–4 styles, lire, exporter.
2. Une transcription en « Auto (phrases) » avec Bubble ou Rétro 3D (phrases longues).
3. Pile avec beaucoup de mots par sous-titre : rien ne doit sortir de l'image.
4. Envoyer le diagnostic (section « Fluidité » : la ligne « pas prêtes à temps » doit être
   à 0 ou presque).

Validation : 313 tests réussis + recette complète.
