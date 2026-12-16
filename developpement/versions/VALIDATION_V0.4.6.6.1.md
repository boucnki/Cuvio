# Validation CutDeck V0.4.6.6.1

Révision corrective de la V0.4.6.6, centrée sur la stabilité et la fidélité du
moteur de titres natifs.

## Correctifs intégrés

- supersampling adaptatif des titres agrandis, partagé par le lecteur et l’export ;
- limite commune de dimension et de mémoire dans le graphe FFmpeg aux zooms extrêmes ;
- marges de glyphes DirectWrite prises en compte pour éviter les découpes ;
- hauteur de mise en page adaptée aux textes longs et multilignes ;
- encodage PNG effectué par Qt en C++ sur Windows, avec repli Python portable ;
- ordre graphique identique : les titres sont composés au-dessus des pistes vidéo ;
- repli automatique du moteur natif vers Qt après un échec de rendu réel ;
- test d’installation qui crée un contexte et rend effectivement un titre ;
- extraction audio indépendante du cache des titres ;
- contrat `native_title_styles_v2` empêchant la perte silencieuse de styles ;
- activation automatique de l’alpha au premier choix d’une couleur d’effet ;
- protection du nettoyage de cache contre les générations concurrentes.

## Validation automatisée

- compilation Python complète ;
- 33 tests : 30 réussis, 3 tests GUI ignorés sous Linux faute de PySide6 ;
- graphe FFmpeg réel validé avec un titre à 1000 % ;
- DLL Windows x64 ABI 1 reconstruite avec l’identifiant
  `cutdeck-text-renderer-0.4.6.6.1-abi1-zig-x64` ;
- validation des transitions stables et du présentateur audio/vidéo conservée.

Les tests visuels DirectWrite/Direct2D et les trois tests GUI restent à exécuter
sur un poste Windows équipé de PySide6 ; l’installateur effectue désormais un
smoke test natif réel avant de déclarer l’installation valide.
