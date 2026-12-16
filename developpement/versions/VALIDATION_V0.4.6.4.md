# Validation CutDeck V0.4.6.4 — éditeur de titres

## Fonctionnel

- nouvel onglet **Texte** dans le panneau de gauche ;
- raccourci global **T** ;
- clic dans le lecteur pour positionner un titre à la tête de lecture ;
- ajout rapide au centre ;
- clips de titre violets sur des pistes vidéo marquées graphiques ;
- édition depuis l’inspecteur : texte, police, taille, gras, italique,
  alignement, couleur, opacité, position, échelle, rotation et durée ;
- suppression par l’inspecteur, la timeline ou la touche Suppr. ;
- annuler/rétablir et sauvegarde dans le schéma projet V2.

## Rendu

Le cache de textures et le sous-graphe FFmpeg restent partagés entre le lecteur
et l’export. La DLL DirectWrite/Direct2D est utilisée lorsqu’elle est présente ;
un rendu raster CPU Qt prend automatiquement le relais dans une installation
source sans DLL, avec le même chemin de composition lecteur/export.

## Vérifications automatisées

- compilation Python de l’ensemble de `src` ;
- 20 tests unitaires : contrats natifs, migration projet V2, cache/parité
  lecteur-export et cycle complet création/édition/déplacement/durée/suppression ;
- sauvegarde immédiate d’une saisie encore dans la fenêtre de debounce ;
- suppression pendant une saisie, puis annulation avec restitution exacte du texte ;
- rafraîchissement de projet sans perte de la saisie en cours ;
- 30 cycles GUI création/sélection/édition/suppression/annulation/rétablissement ;
- export H.264/AAC réel de 3 secondes en 640×360 ;
- contrôle image avant, pendant et après le titre dans le lecteur et l’export ;
- sauvegarde/réouverture exacte de tous les champs du titre ;
- rapport de diagnostic contenant les titres et leurs paramètres ;
- contrôle de l’archive après extraction.

## Correctifs de l’audit pré-recette

- une saisie en attente est maintenant validée avant enregistrer, enregistrer
  sous, exporter, annuler/rétablir, ouvrir, créer un projet ou quitter ;
- la suppression ne peut plus déclencher une modification tardive d’un titre
  déjà détruit ;
- un rafraîchissement de la timeline ne remplace plus le texte tapé pendant le
  délai de validation ;
- le champ de texte reçoit immédiatement le focus après la pose dans le lecteur ;
- correction de la feuille de style invalide des panneaux IA afin de supprimer
  les avertissements Qt parasites pendant les tests.

## Périmètre volontaire

Cette version livre les titres statiques. Les titres animés, les modèles
avancés, le contour, l’ombre, l’arrière-plan et l’éditeur de sous-titres ne sont
pas intégrés dans cette itération.
