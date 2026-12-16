# Validation CutDeck V0.4.7.0

## Périmètre

Cette livraison introduit uniquement le modèle non destructif des animations
de titres. Elle n’ajoute pas encore les recettes visuelles de la V0.4.7.1.

## Invariants vérifiés

- les catégories `entry`, `accent` et `exit` sont indépendantes ;
- remplacer ou retirer une catégorie laisse les keyframes manuelles identiques
  octet pour octet après sérialisation JSON ;
- les recettes futures produisent des contributions relatives (offsets ou
  multiplicateurs) composées au-dessus des valeurs manuelles ; une contribution
  neutre restitue exactement le réglage manuel ;
- les paramètres de preset sont des données JSON bornées et ne peuvent pas
  contenir d’objet Python arbitraire ;
- les durées demandées sont exprimées en images et restent inchangées lorsque
  le plan doit être comprimé ;
- les plages calculées sont demi-ouvertes, ordonnées et sans chevauchement ;
- les titres trop courts dégradent les effets de manière déterministe ;
- 24, 25, 30, 50, 60, 29,97 et 59,94 i/s suivent la cadence rationnelle ;
- un aperçu lancé au milieu d’un titre conserve l’horloge de la composition ;
- un projet ancien charge une composition vide et ne change pas visuellement ;
- un projet utilisant la composition annonce
  `native_title_animation_composition_v1`.

## Validation automatisée

- suite Python : 45 tests, 42 réussis et 3 tests GUI ignorés lorsque PySide6
  n’est pas installé dans l’environnement de validation ;
- validation des dix transitions stables conservée ;
- validation du présentateur vidéo et des cadences conservée ;
- DLL Windows x64 reconstruite avec l’identité
  `cutdeck-text-renderer-0.4.7.0-abi1-zig-x64`.

Le test visuel Windows reste nécessaire avant la V0.4.7.1, mais aucune recette
d’animation n’est active dans cette livraison : le rendu des titres existants
doit donc être strictement inchangé.
