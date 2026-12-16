# CutDeck V0.5.0 — clôture des sous-titres

Fin de la feuille de route des sous-titres commencée en V0.4.8.0. Cette version ne change
pas l'interface : elle termine la **recette complète** et met le **guide** à jour.

## Ce que les sous-titres savent faire (récapitulatif)
- Transcription locale (Whisper, GPU NVIDIA en mode léger int8_float16, repli automatique),
  import / export SRT et WebVTT.
- **29 styles**, animations mot à mot, options du mot clé pour tous les styles (taille,
  Grossit, Balayage, Fantôme, Fondu, Majuscule À Chaque Mot), menu **Couleurs**.
- Choix du **mot clé**, **style / position propres** à un sous-titre, **Rechercher /
  remplacer**, **Mes styles**.
- Sous-titres qui **suivent le montage** (couper, déplacer, rogner, supprimer, vitesse).
- Lecteur fluide (images réduites, préparation en parallèle), **export identique au
  lecteur**, de 24 à 60 i/s, horizontal ou vertical jusqu'en 4K.

## Derniers ajustements
- Le lecteur prépare aussi, en priorité, la **première image des 4 sous-titres suivants** :
  même juste après un changement de style, un sous-titre ne démarre plus vide.

## Recette
Résultats détaillés : `developpement/recette/RAPPORT_V0.5.0.md` (928 cas de rendu, export =
lecteur sur les 29 styles, 3 000 sous-titres, textes aléatoires, 300 montages aléatoires,
lecture simulée avec rendu lent). Tous les scripts sont dans `developpement/recette/`.

## Guide
`GUIDE_SOUS_TITRES.md` réécrit : création, correction, suivi du montage, styles et options,
lecture, export, diagnostic.

Validation : 342 tests réussis + recette complète.
