# CutDeck V0.10.9.1 — Correctif : vidéos AV1 (YouTube) et fond vert lent

**« Préparation lecture fluide » bloquée à 0 %.** Ta vidéo fond vert téléchargée de YouTube est en **AV1**, un format que la carte graphique (GTX 1650) ne sait pas décoder. CutDeck essayait quand même la voie NVIDIA et restait bloqué.
- Une vidéo AV1 passe maintenant directement par le décodage classique. Elle se prépare en quelques secondes (26 s de vidéo).
- Sécurité ajoutée : si une préparation n'avance plus pendant 30 s, elle est arrêtée et CutDeck essaie la méthode suivante. Plus jamais bloqué à 0 %.

**Fond vert qui « bug de fou ».** Sans préparation, le lecteur incrustait l'image 1080p en entier (7 images/s, 15 s pour afficher une image après un réglage). C'est pour ça que changer la taille ou la position semblait ne rien faire : le changement était bien pris en compte, mais l'image mettait 15 s à arriver.
- Avec la préparation qui marche, et l'incrustation faite à la taille du lecteur, l'aperçu redevient fluide.
- L'export reste en pleine qualité.
