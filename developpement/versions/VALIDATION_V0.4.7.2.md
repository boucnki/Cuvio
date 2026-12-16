# Validation CutDeck V0.4.7.2

## Pack dynamique contrôlé

Animations ajoutées :

- Entrée : Drop In, Bounce In, Whip In, Spin In, Blur In, Elastic In ;
- Sortie : Drop Out, Bounce Out, Whip Out, Spin Out, Blur Out ;
- Accent : Impact.

Le catalogue est commun au panneau Texte et à l’inspecteur. Les recettes sont
des contributions relatives aux propriétés et keyframes manuelles du titre.

## Correctifs structurels

- le flou demandé par une recette active désormais le filtre d’export même si
  la propriété manuelle de flou vaut zéro ;
- la rotation demandée par Spin emprunte le même chemin animé dans le lecteur
  et à l’export ;
- Impact reste une impulsion d’échelle : le cumul redimensionnement dynamique +
  flou `geq`, qui faisait planter FFmpeg sur certaines constructions, a été
  volontairement écarté ;
- les facteurs de supersampling anticipent Bounce, Elastic et Impact afin de
  préserver la netteté pendant leur dépassement.

## Validation automatisée

- 55 tests exécutés : 52 réussis, 3 tests GUI ignorés faute de PySide6 dans
  l’environnement Linux ;
- 26 graphes FFmpeg réels validés, couvrant toutes les directions de Whip,
  Spin et Blur ;
- les 12 animations essentielles V0.4.7.1 restent validées ;
- sélection stable des transitions vidéo et présentateur audio/vidéo validés ;
- compilation Python intégrale sans erreur ;
- DLL DirectWrite/Direct2D Windows x64 recompilée avec l’identifiant
  `cutdeck-text-renderer-0.4.7.2-abi1-zig-x64`.

## Validation Windows restante

La fluidité visuelle, le ressenti des courbes et les trois tests GUI doivent
être confirmés sur la machine Windows cible. Aucun résultat automatisé Linux ne
remplace ce contrôle matériel.
