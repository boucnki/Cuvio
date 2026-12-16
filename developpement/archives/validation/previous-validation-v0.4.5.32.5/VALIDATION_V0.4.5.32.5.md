# Validation CutDeck V0.4.5.32.5

Statut automatisé : **PASS**.

- Compilation Python : OK.
- Bibliothèque : 43 packages, 54 transitions visibles, 18 familles.
- Recette moteur native + fallback : 602 frames.
- Flux live lossless : 43/43 packages sans écran noir ni doublon consécutif dans la fenêtre de transition.
- Régression HEVC ~30,05 fps -> 30 fps : Blur Dissolve, Horizontal Blur, Vertical Blur, Film Burn, Shake II, Smooth Push et Cross Zoom : OK.
- Cadenceur/paint-ack : 180/180 frames à 24, 25, 30, 50 et 60 fps avec stalls simulés de 80/200/65 ms.
- Stress ABI 8 : OK.
- Single-flight : 8 demandeurs, 1 producteur.
- Export mixte H.264/H.265 : OK.
- Packages `.cuttransition` : inchangés ; empreintes dans `PACKAGE_SHA256_V0.4.5.32.5.json`.

Limite honnête : la matrice D3D11/WARP sur plusieurs GPU Windows physiques n'est pas exécutable dans l'environnement de validation Linux.
