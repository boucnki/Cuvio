# CutDeck V0.6.1 — file d'exports et plusieurs formats

## Nouveau
- **Les exports tournent en arrière-plan** : après « Exporter », la fenêtre se ferme et
  tu peux continuer à monter. Chaque export utilise le projet tel qu'il était au moment
  où tu l'as ajouté (une modification ensuite ne change pas un fichier en attente).
- **File d'exports** (Fichier ▸ File d'exports…, Ctrl+Maj+E) : les exports se font l'un
  après l'autre, avec leur progression. Pour chacun : Annuler, Ouvrir le dossier,
  Réessayer, Retirer, Détails en cas d'échec. Boutons « Tout annuler » et « Effacer les
  terminés ».
- **Plusieurs formats en un clic** : dans la fenêtre d'export, « Autres formats en même
  temps » ajoute par exemple le 9:16 et le MP3 au fichier principal. Ils sont rangés à
  côté : « Film.mp4 », « Film - 9x16.mp4 », « Film - Audio.mp3 ». CutDeck retient ta
  sélection.
- **Exporter l'image affichée** (Fichier) : l'image sous la tête de lecture en PNG ou
  JPEG, à la taille du projet, avec titres et sous-titres. Pratique pour une miniature.
- Fin d'un lot : la barre des tâches clignote et une seule fenêtre récapitule les
  fichiers créés (avec « Ouvrir le dossier »). La barre d'état affiche « Export 2/3 ».
- Les exports en arrière-plan ont une **priorité basse** : le montage et la lecture
  restent fluides pendant qu'ils tournent.
- Quitter CutDeck pendant un export demande confirmation.

## Diagnostic
Nouveaux événements : `export_queue_add`, `export_queue_job_end`.

Validation : 363 tests réussis + recette des exports (tous préréglages) + file réelle
(4 fichiers, annulation, nouvel essai).
