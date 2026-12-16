# Validation CutDeck V0.4.7.6.2

Cette itération remplace l’ancien catalogue hétérogène par vingt-quatre styles
natifs organisés en six familles de quatre. Elle ne change ni le modèle de
titre, ni le moteur DirectWrite/Direct2D, ni les recettes d’animation.

## Catalogue

| Famille | Styles |
| --- | --- |
| Minimal | Blanc essentiel, Fin espacé, Noir moderne, Mono discret |
| Éditorial | Élégance serif, Magazine italique, Documentaire, Citation fine |
| Cinéma | Générique large, Or classique, Noir & blanc, Festival rouge |
| Contour & volume | Outline blanc, Outline noir, Ombre dure, Néon discret |
| Créateur | Impact jaune, Pop corail, Gaming cyan, Vlog menthe |
| Information | Lower third ligne, Lieu minimal, Date mono, Chapitre éditorial |

## Garanties

- chaque style utilise uniquement une police embarquée en V0.4.7.6.1 ;
- les vingt-quatre dictionnaires visuels sont distincts ;
- aucun style n’ajoute ou ne remplace une animation ;
- les clips déjà présents conservent leur style détaché du catalogue ;
- les favoris et récents des anciens presets intégrés sont redirigés vers leur
  équivalent le plus proche ;
- la recherche et le filtre suivent l’ordre des six familles ;
- les styles couvrent contour simple/double, ombre, dégradé, extrusion, lueur,
  casse, espacement et ligne décorative sans multiplier les fonds en cartouche.

## Validation automatisée

- 136 tests Python réussis ;
- 5 tests GUI ignorés faute de PySide6 dans l’environnement Linux de contrôle ;
- les vingt-quatre styles survivent à un cycle complet sauvegarde/réouverture ;
- compilation de tous les modules Python réussie ;
- DLL DirectWrite et validateur Windows x64 toujours présents et inchangés ;
- sélection réduite des dix transitions vidéo stables toujours validée.

## Validation à exécuter

- ouvrir la bibliothèque de styles et vérifier les six filtres ;
- appliquer les vingt-quatre styles sur un titre animé ;
- confirmer que l’animation Entrée / Accent / Sortie reste identique ;
- comparer lecteur et export pour les styles Or classique, Festival rouge,
  Pop corail, Gaming cyan et Lower third ligne ;
- vérifier les formats horizontal et vertical sous Windows.
