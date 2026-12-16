# Validation CutDeck V0.4.6.1

## Rendu natif

- DirectWrite mesure le texte UTF-8, les accents, les lignes et la baseline ;
- Direct2D/WIC produit une surface CPU BGRA8 prémultipliée transparente ;
- D3D11 WARP produit la même géométrie et possède un repli WIC/CPU permanent ;
- la mémoire de la surface appartient à l'appelant ;
- tous les objets COM, WIC, Direct2D, DXGI et D3D utilisent une durée de vie
  déterministe ;
- un contexte ne peut être utilisé que depuis son thread de création.

## Banc Windows

`BUILD_NATIVE_TITLES.cmd` compile la DLL et exécute automatiquement CTest :

- mesure répétée strictement identique ;
- 32 images CPU identiques bit à bit ;
- 32 images WARP identiques bit à bit ;
- métriques CPU/WARP identiques ;
- validation de l'alpha prémultiplié et de la transparence ;
- 2 048 rendus par backend après préchauffage ;
- 128 créations/destructions alternées CPU/WARP ;
- contrôle de la mémoire privée en deux fenêtres et du nombre de handles ;
- refus d'un UTF-8 invalide et d'un tampon trop petit sans aucune écriture ;
- croissance maximale : 16 Mio au premier palier puis 4 Mio en régime stable.

Les références `reference-cpu.pam` et `reference-warp.pam` sont générées dans
`build/native-title/windows-x64-release/reference-images`.

## Limite de cette itération

La DLL n'est pas encore chargée par l'interface CutDeck. Elle ne peut donc pas
affecter le démarrage de la lecture, la timeline ou l'export. L'intégration
commencera après le modèle `TitleClip`.
