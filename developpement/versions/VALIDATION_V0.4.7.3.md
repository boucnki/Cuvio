# Validation CutDeck V0.4.7.3

## Animations avancées

- Entrée : Typewriter, Swing, Flip In, Spiral In et Word Bounce ;
- Sortie : Flip Out et Spiral Out ;
- Accent : Shake, Wobble et Rubber Band.

Typewriter segmente le texte par graphème Unicode réel. Word Bounce construit
des cellules distinctes par image et anime chaque mot avec un retard borné.
Swing compense la translation provoquée par la rotation autour du centre afin
de conserver un ancrage visuel en haut du titre. Flip emploie une échelle X/Y
anisotrope et Spiral limite volontairement son rayon et son angle.

## Stabilité et performances

- un seul atlas PNG mis en cache par titre, sans vidéo intermédiaire ;
- sélection de cellule calculée par la même horloge en lecture et à l’export ;
- limite stricte de 48 cellules et 12 millions de pixels d’atlas, soit environ
  48 Mio en BGRA brut ;
- Shake et Wobble déterministes, sans générateur aléatoire par image ;
- paramètres bornés et retour exact aux valeurs/keyframes manuelles ;
- repli automatique vers une texture statique lorsqu’un titre ne peut pas être
  découpé utilement ou que sa surface ne permet pas plusieurs cellules.

## Validation automatisée

- 62 tests exécutés : 59 réussis et 3 tests GUI ignorés faute de PySide6 dans
  l’environnement Linux ;
- catalogue, segmentation Unicode, génération/cache des atlas, déterminisme et
  non-destruction des keyframes couverts par ces tests ;
- les 16 cas avancés, directions comprises, sont exécutés par FFmpeg ;
- les 12 cas essentiels et 26 cas dynamiques restent exécutés par FFmpeg, soit
  54 graphes de titres validés au total ;
- présentateur audio/vidéo et sélection stable des transitions validés ;
- compilation Python intégrale sans erreur ;
- DLL DirectWrite/Direct2D Windows x64 recompilée avec l’identifiant
  `cutdeck-text-renderer-0.4.7.3-abi1-zig-x64`.

## Validation Windows restante

Les trois tests GUI Qt, la fluidité visuelle et le ressenti des courbes doivent
être confirmés sur la machine Windows cible. L’automatisation Linux vérifie les
contrats et les graphes FFmpeg, mais ne remplace pas ce contrôle matériel.
