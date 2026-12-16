# Validation CutDeck V0.4.5.32.7

## Correctifs ciblés

- Crash Windows à l'ajout d'une transition : suppression de la désélection
  réentrante et transaction de sélection Qt protégée pendant les reconstructions.
- Démarrage lent par Espace/Play : amorçage ramené de 12 à 2 frames vidéo et
  de 220 à 100 ms d'audio.
- Le chemin de lecture reste non bloquant : une transition lourde absente du
  cache ne peut pas être calculée dans le thread de lecture.

## Résultats automatiques

- compilation Python : **PASS** ;
- garde cycle de vie Qt + amorçage : **PASS** ;
- recette générale : **PASS_AUTOMATED** ;
- 43 transitions dans le graphe live HEVC : **PASS**, aucun doublon, aucune
  frame noire et aucune fuite après la fenêtre ;
- cadence 24/25/30/50/60 et 29,97/59,94 : **PASS**, séquence exacte ;
- cache single-flight : **PASS**, 8 demandeurs pour 1 seul producteur ;
- moteur natif ABI 8 : **PASS**, 860 rendus et 86 rendus concurrents ;
- export mixte H.264/H.265 : **PASS**.

## Limite de validation

Le conteneur de validation n'exécute pas l'interface PySide6 ni D3D11/WARP.
Le crash a été corrigé à partir de la pile Windows exacte fournie, puis protégé
par une recette structurelle. Le test final à effectuer sur le PC concerné est :

1. ouvrir le projet qui a produit le journal ;
2. ajouter puis remplacer plusieurs transitions ;
3. lancer/arrêter dix fois avec Espace ;
4. relever `startup_ms` dans le diagnostic si un démarrage dépasse une seconde.

La durée réelle reste dépendante du délai de la première frame FFmpeg, mais
CutDeck n'attend désormais plus artificiellement 12 frames avant de répondre.
