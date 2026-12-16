# Validation CutDeck V0.4.5.32.6

## Résultats automatisés

- compilation Python complète : PASS ;
- recette générale, sauvegarde, undo/redo et export mixte H.264/H.265 : PASS ;
- moteur C++ CPU ABI 8 : 860 rendus, 86 appels concurrents, aucune erreur ;
- cache single-flight : 8 demandeurs, 1 seul producteur ;
- cadenceur : 180/180 frames à 24, 25, 30, 50, 60, 29,97 et 59,94 fps ;
- flux live : 43/43 packages, plus les 7 cas HEVC 30,05 fps historiquement problématiques ;
- écrans noirs dans les transitions : 0 ;
- doublons internes : 0 ;
- images modifiées hors de la fenêtre de transition : 0 ;
- quatre effets atteignent exactement B une frame avant leur endpoint : Dream Bloom,
  Grunge Reveal, Punch Zoom et Souris grignoteuse. Ce maintien final de 33 ms
  est distingué d'un retour à une ancienne image.

## Réparations couvertes

- lecture non bloquante lorsque le carrier n'est pas encore prêt ;
- préparation indépendante de lecture/pause/seek ;
- transport A/B réellement RGBA/NUT ;
- fermeture FFmpeg avant nettoyage des fichiers temporaires Windows ;
- invalidation des anciens caches par le schéma 10 ;
- intervalle A/B continu et dernière frame protégée sans fuite hors raccord ;
- image en pause et lecture raccordées au même carrier ;
- auto-répétition de la touche Espace désactivée ;
- recette refusant désormais les faux PASS dus à un repli hard-cut.

## Limite

Les validations ont été exécutées sous Linux avec la source C++ compilée en
backend CPU ABI 8. Les DLL Windows sont présentes mais D3D11/WARP et le
comportement réel du pilote Windows doivent encore être vérifiés sur le PC de
test avec `VALIDATION_V32_WINDOWS.cmd`.
