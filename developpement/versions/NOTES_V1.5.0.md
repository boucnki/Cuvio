# Cuvio V1.5.0 — performances d'ensemble

Mesuré sur les diagnostics de Clément (Windows, GTX 1650 Max-Q, 8 fils) et ici (2 cœurs).

## Démarrage (10 à 13 s avant la fenêtre chez Clément)
- Pendant que Windows prépare la carte son (3,9 s chez Clément, carte son virtuelle
  SteelSeries Sonar), le code de la fenêtre se charge **en parallèle** (2,5 s gagnées).
- La feuille de style est posée **après** la construction de la fenêtre : construction
  1,64 s -> 1,14 s ici (-30 %), environ 0,9 s de moins chez Clément.
- L'écran de démarrage (logo) affiche « Préparation du son de Windows… » au lieu d'une
  deuxième petite fenêtre.

## Pendant le montage
- **Titres préparés hors de l'interface** : changer un préréglage, une police, une ombre
  ou une animation de titre gelait l'écran 0,5 s (rendu de la texture et de ses images
  animées). L'image précédente reste affichée le temps du rendu, puis le nouveau style
  apparaît ; un double-clic sur un titre attend son rendu si besoin.
- Galerie des styles de sous-titres : vignettes chargées une par une (0,5 s de gel avant).
- Menus : le dossier des exemples n'est plus recherché sur le disque à chaque mise à jour
  des menus (jusqu'à 0,4 s sous Windows).

## Diagnostic
- Quand la carte graphique refuse l'encodage rapide (chez Clément : NVENC refusé, Intel QSV
  pris à la place), la raison exacte est notée dans le diagnostic.
