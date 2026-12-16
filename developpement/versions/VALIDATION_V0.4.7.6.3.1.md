# Validation CutDeck V0.4.7.6.3.1

## Correctifs livrés

- trois onglets réels sous la composition actuelle : Entrée, Accent et Sortie ;
- galerie filtrée par catégorie, avec deux vignettes par ligne conservées ;
- composition active en bleu contrasté, texte blanc et point d’activité dans
  l’onglet correspondant ;
- répétitions multiples réparties sur toute la zone stable du titre ;
- cadence identique dans le lecteur et dans les expressions d’export FFmpeg ;
- vitesse conservée comme variation de courbe sans déplacer les départs
  réguliers des cycles ;
- compatibilité des projets V2 et des 34 animations existantes.

## Reproduction corrigée

Le diagnostic utilisateur enregistrait Pulse ×4 avec une durée de 64 images
au milieu d’un titre de cinq secondes. Les quatre cycles étaient donc tassés
sur environ 2,1 secondes. Le runtime étend maintenant les accents répétés de la
fin de l’Entrée au début de la Sortie. Sans Entrée ni Sortie, ils couvrent toute
la durée du titre.

## Vérifications automatiques

- 149 tests exécutés : 144 réussis et 5 ignorés faute de runtime Qt graphique ;
- compilation Python complète sans erreur ;
- validation des packs essentiel, dynamique et avancé ;
- validation de la sélection stable des transitions ;
- cas dédié Pulse ×4 / 4 secondes : un cycle dans chacun des quatre quarts,
  dernier cycle présent jusqu’à la fin ;
- cas dédié vitesse 200 % : mêmes points de départ réguliers dans le lecteur et
  l’expression d’export.

## Limite de l’environnement de validation

L’interface Qt Windows n’est pas exécutable dans cet environnement Linux. La
construction des widgets est néanmoins couverte structurellement et le paquet
Windows conserve les DLL natives déjà validées de la V0.4.7.6.3.
