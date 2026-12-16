# Validation CutDeck V0.4.7.6.0

Cette itération ajoute les propriétés visuelles natives des titres sans modifier
les identifiants ni le calcul des animations existantes.

## Propriétés ajoutées

- espacement des lettres et casse non destructive ;
- remplissage en dégradé deux couleurs avec angle ;
- second contour ;
- extrusion colorée avec profondeur et angle ;
- lueur colorée ;
- ligne décorative au-dessus, en dessous, à gauche ou à droite.

Les réglages sont disponibles dans l’onglet Texte et dans l’inspecteur de titre
grâce au même composant partagé. Le cache inclut toutes les nouvelles valeurs.

## Compatibilité

- les valeurs par défaut sont visuellement neutres ;
- les anciens projets restent en schéma projet V2 et conservent leur rendu ;
- un projet utilisant ces propriétés déclare `native_title_visuals_v3` ;
- l’ABI native reste en version 1 et la structure est étendue uniquement en fin ;
- la DLL accepte encore la taille historique de `cdtr_text_style` ;
- si une ancienne DLL ABI 1 est trouvée, seuls les titres enrichis utilisent le
  repli Qt, sans désactiver le rendu natif des autres titres.

## Validation automatisée

- 122 tests Python réussis, 5 tests GUI ignorés faute de PySide6 dans
  l’environnement de validation ;
- compilation Python complète réussie ;
- schéma JSON validé ;
- tests ajoutés pour la sérialisation, les limites, la casse Unicode, le contrat
  ctypes append-only, la négociation de fonctionnalité et le repli sélectif.

## Validation Windows à exécuter

Exécuter `BUILD_NATIVE_TITLES.ps1` dans une invite développeur Visual Studio
2022. Le script compile la DLL x64, lance le validateur CPU/WARP et copie le
binaire validé dans `native/bin` et `resources/native`.
