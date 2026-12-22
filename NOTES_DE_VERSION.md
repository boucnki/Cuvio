# Cuvio V1.13.0 — plusieurs médias d'un coup, onglet IA > Montage, connecteur Claude réparé

## Plusieurs médias sur la timeline
- Sélectionner plusieurs médias puis les glisser sur la timeline en pose **tous**, à la
  suite. La sélection se perdait quand la liste des médias se mettait à jour toute seule
  (aperçus 4K prêts, médias retrouvés…) : il n'en restait qu'un. Elle est maintenant
  gardée. Le bouton « Ajouter les N médias au montage » marche aussi.

## Onglet IA > Montage
- Nouvelle catégorie **Montage** dans l'onglet IA, pour les outils qui travaillent sur
  toute la séquence : **Carte d'ennui**, **Copier un style** (copier le style d'une
  vidéo), **Best of**, **Recadrage auto**. Ils quittent le menu Séquence (toujours
  trouvables avec Ctrl+K).

## Connecteur Claude
- Claude Desktop range maintenant ses réglages dans `%LOCALAPPDATA%\Claude-Data\…` :
  « Brancher Claude Desktop » écrivait dans l'ancien dossier, que Claude ne lit plus.
  Cuvio écrit maintenant au bon endroit.
- L'ancienne extension **CutDeck** encore installée dans Claude (« CutDeck ne répond
  pas ») est reconnue : Cuvio lui répond (elle passe la main au connecteur de Cuvio, avec
  tous ses outils). La fenêtre du connecteur conseille de la désinstaller (Claude ›
  Paramètres › Extensions) pour ne pas avoir les outils en double.

## Carte d'ennui
- Un plan est « figé » à partir de 6 s (rouge à 12 s), et la correction le recoupe
  toutes les ~4 s : une 2e analyse ne redemande plus de recouper les mêmes plans.
