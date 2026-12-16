# CutDeck V0.18.11 — Freesound : clé refusée

Test de la V0.18.10 : Claude voit bien `search_sounds` en ligne, mais Freesound répond « clé refusée ».
- Si la clé du menu Claude › Clés est refusée, CutDeck essaie la clé intégrée avant d'abandonner.
- Le message d'erreur donne maintenant le code et la raison renvoyés par Freesound (ex. « HTTP 401 : Invalid token »), et rappelle de copier le **Client secret** (pas le Client id) sur freesound.org/apiv2/apply.
- Openverse son : si rien n'est trouvé dans la catégorie « effets sonores », nouvelle recherche sans catégorie.

Contenu de la V0.18.10 : Freesound via search_sounds / audio_id, harmoniser les couleurs en tâche de fond, reprise de l'export après erreur mémoire, journal des appels de Claude.
