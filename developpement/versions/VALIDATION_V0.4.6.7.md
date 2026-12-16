# Validation CutDeck V0.4.6.7

## Périmètre livré

- keyframes communes des titres pour position X/Y, échelle uniforme/X/Y,
  rotation, opacité, crop gauche/droite et flou directionnel ;
- quantité et angle du flou animables indépendamment ;
- interpolation douce, linéaire et maintien ;
- boutons de keyframe dans l’inspecteur Texte, synchronisés à la tête de lecture ;
- manipulation directe compatible avec les courbes existantes ;
- même fonction d’interpolation pour le lecteur et le graphe d’export ;
- valeurs neutres lors de l’ouverture des projets antérieurs ;
- contrat `native_title_animation_v1` contre la perte silencieuse de données.

## Validation automatisée

- compilation Python complète ;
- 37 tests : 34 réussis et 3 tests GUI ignorés sous Linux faute de PySide6 ;
- round-trip projet des onze propriétés et de leurs courbes ;
- vérification du plafond d’échelle titre à 1000 % ;
- parité du sous-graphe de titres entre aperçu et export ;
- exécution réelle par FFmpeg d’un titre avec échelle X/Y, crop, flou
  directionnel et déplacement animé ;
- DLL Windows x64 ABI 1 reconstruite avec l’identifiant
  `cutdeck-text-renderer-0.4.6.7-abi1-zig-x64`.

## Validation Windows restante

Les interactions de l’inspecteur, le glisser-déposer dans le lecteur et le rendu
DirectWrite/Direct2D doivent encore être vérifiés dans l’application installée
sur Windows. Le test recommandé consiste à poser deux points par propriété,
comparer le lecteur à un export court, puis tester les trois interpolations.
