# Validation CutDeck V0.4.6.6 — Styles de titres natifs

## Livré

- contour coloré et épaisseur réglable ;
- ombre RGBA, décalage X/Y et flou ;
- arrière-plan RGBA, marges X/Y et coins arrondis ;
- interlignage et largeur de bloc avec retour à la ligne automatique ;
- contrôles identiques dans le panneau Texte et l'inspecteur ;
- sérialisation V2 rétrocompatible et cache partagé lecteur/export ;
- marges d'effets symétriques évitant la découpe et le déplacement de l'ancre ;
- DLL Windows x64 `cutdeck-text-renderer-0.4.6.6-abi1-zig-x64`.

## Vérifications exécutées

- compilation croisée C++20 Windows x64 avec Zig : réussite ;
- DLL PE32+ x86-64 présente dans `resources/native` et `native/bin` ;
- empreinte SHA-256 identique dans les deux emplacements :
  `7c8d508882d1b8ff6e8b92ca2bc5a2a9de08302d54f3e3a29a3e3fea7e3a27bf` ;
- 30 tests Python : réussite, 3 tests GUI ignorés faute de PySide6 dans
  l'environnement de construction ;
- validation des 10 transitions stables : réussite ;
- validation du présentateur audio/vidéo à 24, 25, 30, 50, 60, 29,97 et
  59,94 i/s : réussite, aucune duplication ni remontée temporelle ;
- le banc C++ CPU/WARP avec effets complexes compile et sera exécuté par
  `BUILD_NATIVE_TITLES.cmd` sur Windows (références, déterminisme et fuites).

## Test Windows conseillé

Créer un titre multiligne, lui appliquer simultanément un contour de 6 px, une
ombre de 16 px et un fond arrondi avec 24 px de marge. Vérifier le même arrêt
sur image dans le lecteur et dans un export, puis relancer avec le repli CPU.
