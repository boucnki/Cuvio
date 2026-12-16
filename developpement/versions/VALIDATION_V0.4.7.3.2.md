# CutDeck V0.4.7.3.2 — bibliothèque et repères de titres

## Livré

- 10 styles natifs intégrés, indépendants de toute extension Premiere ;
- recherche multi-mots, catégories, favoris et historique récent ;
- enregistrement et suppression de styles utilisateur dans un fichier séparé du projet ;
- application non destructive : chaque titre reçoit sa propre copie normalisée du style ;
- miniatures locales sans média ni ressource réseau ;
- zones de sécurité action/titre et axes de centrage dans le lecteur ;
- magnétisme du titre sur le centre, les zones sûres et les bords du cadre ;
- repères exclusivement éditoriaux, absents du rendu et de l’export.

## Compatibilité

- aucun changement du schéma projet V2 ;
- les projets et titres V0.4.6/V0.4.7 restent valides ;
- les presets utilisateur défectueux ou d’une version inconnue sont ignorés sans bloquer CutDeck ;
- le moteur DirectWrite conserve l’ABI 1.

## Validation automatisée

- catalogue intégré unique et styles bornés ;
- persistance, recherche, favoris, récents et suppression ;
- corruption du fichier de presets tolérée ;
- copie indépendante des styles appliqués ;
- magnétisme testé en horizontal et vertical ;
- régression complète des contrats titres, animations, projet et rendu natif.

La validation d’interface Windows réelle reste à effectuer sur la machine cible : création,
sélection, déplacement magnétique, lecture et export d’un titre dans les formats 16:9 et 9:16.
