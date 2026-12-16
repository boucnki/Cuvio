# Validation CutDeck V0.4.6.5.1 — correctif titres

## Régressions corrigées

- rétablissement de l’import `TitleClip` utilisé par `slice_project` : le
  moteur de lecture peut de nouveau préparer un projet contenant un titre ;
- test direct du chemin qui avait produit `name 'TitleClip' is not defined` ;
- échelle propre aux titres portée à 1000 %, sans modifier la limite de 400 %
  des clips vidéo ;
- inspecteur et manipulation par les coins alignés sur cette nouvelle limite ;
- ajout d’une poignée de durée sur le bord droit des clips texte ;
- la durée glissée s’aimante aux coupes et à la fin de la vidéo ;
- protection contre l’accès à un `TitleGraphicsItem` Qt déjà détruit après la
  reconstruction de la timeline.

## Vérifications

- compilation Python complète ;
- 22 tests exécutés avec succès ;
- 3 tests GUI conditionnels fournis, à exécuter dans l’installation Windows
  qui contient PySide6 ;
- validation des transitions stables inchangée.
