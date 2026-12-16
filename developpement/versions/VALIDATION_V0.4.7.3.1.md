# CutDeck V0.4.7.3.1 — audit de stabilisation

Date : 1 octobre 2026

## Correctifs intégrés

- Le facteur de suréchantillonnage inclut désormais le dépassement horizontal
  de `Rubber Band`. Le texte reste net et ses glyphes ne sont plus susceptibles
  d’être découpés au pic de l’animation.
- Chaque image d’un atlas animé est contrôlée avant assemblage : dimensions,
  taille du tampon BGRA et échelle de rendu doivent être cohérentes.
- Les métadonnées de cache sont bornées et comparées aux dimensions IHDR du
  PNG. Un atlas tronqué ou incohérent est automatiquement régénéré avant le
  lecteur ou l’export.
- Une durée d’animation invalide dans un ancien projet revient à la valeur sûre
  de 12 images au lieu d’empêcher l’ouverture du projet.
- Les structures de projet et autosauvegardes endommagées produisent maintenant
  une erreur CutDeck lisible au lieu de laisser remonter une exception Python.
- La DLL DirectWrite/Direct2D a été recompilée pour Windows x64 avec l’identité
  `cutdeck-text-renderer-0.4.7.3.1-abi1-zig-x64`.

## Résultats automatisés

- 68 tests Python réussis ; 3 tests d’interface Windows ignorés sur la machine
  Linux de compilation.
- 54 cas de graphes de titres réussis : 12 essentiels, 26 dynamiques et 16
  avancés.
- Les 10 transitions conservées exportent correctement ; aucun retour arrière,
  aucune image répétée sur `cinema_shutter`, `crossfade`, `push`, les quatre
  glissements, les deux fondus couleur et `soft_dissolve`.
- Le cadenceur reste monotone à 24, 25, 30, 50, 60, 29,97 et 59,94 i/s, sans
  doublon ni retour temporel dans la simulation audio/vidéo.
- Les trois copies de la DLL livrée ont le même SHA-256 :
  `cb9d2f1602c17d29a7d5fe2df868725b6732a9d3e9ef6ffa9aced144416db5f9`.

## Limite de cette validation

La compilation croisée vérifie le binaire PE x64 et son contrat statique, mais
ne remplace pas le test final sur un vrai poste Windows avec DirectWrite,
Direct2D, WARP, les polices installées et la sortie audio réelle. Le script
`INSTALLER_CUTDECK.ps1` effectue un rendu natif de contrôle pendant
l’installation afin de refuser immédiatement une DLL ou une ABI incompatible.
