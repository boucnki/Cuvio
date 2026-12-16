# CutDeck V0.18.12 — Récupération après plantage, export plus sûr, interface de Claude

## Récupération après plantage
- CutDeck sait si la dernière session s'est mal fermée. Au lancement suivant, une fenêtre « Récupération après plantage » indique de quand date la sauvegarde automatique et si elle est plus récente que le projet enregistré.
- Trois choix : **Récupérer** (toutes les séquences), **Ouvrir la version enregistrée**, **Plus tard** (la sauvegarde est gardée 7 jours dans Autosave › Ignorées au lieu d'être effacée).
- Sauvegarde automatique toutes les 30 s (avant : 45 s), avec les 2 sauvegardes précédentes : si la dernière est abîmée, CutDeck reprend la précédente.

## Export : la cause de la lenteur
- Les sous-titres d'un export en morceaux partagent maintenant un budget mémoire (320 Mo) : la vidéo 9:16 de 3 min qui saturait la mémoire (MemoryError, export refait au processeur : 19 min au lieu de ~3) reste sur la carte graphique.
- Variable `CUTDECK_MEMOIRE_SOUS_TITRES_MO` pour changer ce budget.

## Interface de Claude (menu Claude)
- **Activité de Claude…** : chaque action de Claude, sa durée, réussie ou refusée (avec la raison), et **Annuler jusqu'ici**. La pastille ● Claude passe en rouge quand une action est refusée.
- **Barre des tâches de Claude** (barre d'état) : analyse, couleur, téléchargements… avec progression et **Annuler**.
- **Stop Claude** : arrête ses tâches et coupe son accès d'un clic.
- **Crédits du projet…** : images et sons d'internet utilisés, texte prêt à coller dans la description.
- **Sons et musiques en ligne…** : chercher sur Freesound / Openverse, **▶ écouter**, poser à la tête de lecture.
- **Tester les clés** (fenêtre des clés) : une vraie recherche sur Pexels, Pixabay, Freesound et Openverse, avec la raison d'un refus.

Contient aussi la V0.18.11 (Freesound : clé intégrée en secours, erreur détaillée).
