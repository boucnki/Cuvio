# CutDeck V0.18.10 — Retours du diagnostic de la V0.18.9

- **Freesound / Openverse pour Claude, même avec d'anciens outils** : `search_sounds` ajoute un champ `en_ligne` (sons libres avec `audio_id`), et `add_sound` / `add_music` acceptent `audio_id` (téléchargement + pose). Plus besoin que la conversation ait reçu `search_audio` / `add_audio`.
- **Le connecteur annonce le rafraîchissement de sa liste d'outils** (`listChanged`). Relance une fois INSTALLER_CLAUDE.bat, redémarre Claude Desktop, puis ouvre une nouvelle conversation.
- **Harmoniser les couleurs ne fige plus CutDeck** (194 s de gel mesurés) : mesures en tâche de fond (`get_job`), pose en une seule étape d'annulation.
- **Export : erreur mémoire** (sous-titres 9:16 en parallèle) : nouvel essai avec moins de morceaux à la fois, carte graphique conservée (avant : retour au processeur, 19 min au lieu de ~3).
- **Journal** : chaque appel de Claude (outil, durée, réussite, erreur) apparaît dans le diagnostic (`claude_tool`).
