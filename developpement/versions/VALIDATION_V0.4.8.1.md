# Validation CutDeck V0.4.8.1 — première piste graphique native

## Livré

- Activation explicite depuis la fenêtre Sous-titres : **Afficher dans le
  lecteur et incruster à l’export**.
- Style partagé « Clean » : Inter gras, blanc, ombre noire douce, largeur
  maximale de 80 %, position verticale à 80 % de l’image.
- Adaptation des `SubtitleCue` en couches temporaires du moteur de titres :
  aucune duplication dans `timeline.title_clips` et aucune nouvelle donnée
  sérialisée.
- Lecteur : textures natives DirectWrite/Direct2D, même cache que les titres,
  préchauffage borné au démarrage puis anticipé en arrière-plan.
- Export : les mêmes textures sont composées en une seule piste transparente
  QTRLE/ARGB mise en cache, puis superposées au montage par le graphe canonique.
- Audio : le graphe destiné à la transcription ne matérialise aucune texture
  et reste identique que l’incrustation soit active ou non.
- Anciens projets : `burn_in` reste faux par défaut, donc aucun changement
  visuel à l’ouverture.

## Garanties automatisées

- absence de rendu avec le contrat historique par défaut ;
- couche temporaire correctement minutée et positionnée ;
- partage du cache de texture entre chemins ;
- fenêtre de préchauffage bornée ;
- une seule entrée d’export pour une piste de plus de cent segments ;
- invalidation du cache sur changement de texte, minutage ou style ;
- aucune rasterisation DirectWrite dans le chemin audio seul.

Tests dédiés : `tests/test_subtitle_native_track_v0481.py`.
