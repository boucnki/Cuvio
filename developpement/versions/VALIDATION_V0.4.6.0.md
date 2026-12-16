# Validation CutDeck V0.4.6.0

## Périmètre

Cette itération est structurelle. Aucun titre n'est encore créé ou rendu et la
sélection stable de transitions reste inchangée.

## Garanties automatiques

- migration V1 → V2 sans mutation de la charge source ;
- modification limitée à `schema_version`, `required_features` et
  `timeline.title_clips` ;
- migration idempotente ;
- prise en charge des projets historiques sans marqueur de schéma ;
- refus explicite des schémas futurs et fonctionnalités inconnues ;
- ouverture V1 puis enregistrement V2 ;
- préservation des états de pistes, notamment les pistes graphiques ;
- préservation opaque des futurs enregistrements `title_clips` ;
- correspondance exacte entre fonctions déclarées et exports de la DLL ;
- preset CMake Windows x64 Release et options de reproductibilité vérifiés.

## Commande de test

Depuis la racine du projet :

`python -m unittest discover -s tests -v`

La compilation réelle de la DLL doit être exécutée sur Windows avec Visual
Studio 2022 et CMake 3.25+ via `BUILD_NATIVE_TITLES.cmd`.
