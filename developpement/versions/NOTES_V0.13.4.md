# CutDeck V0.13.4 — Sous-titres : tes retours

Contient aussi les V0.13.0 à V0.13.3.2, pas encore testées.

**Fenêtre Sous-titres plus simple, en trois onglets**
- **Transcrire** : langue, qualité, mots à reconnaître, options, puis les outils d'après (montage par le texte, qui parle, import / export, titres).
- **Style** : la galerie prend toute la place, les 29 styles sont visibles d'un coup. Sur une seule ligne : Taille, Texte, Contour, Animation, Haut / Centre / Bas. Le reste est rangé sous « Plus de réglages ».
- **Texte** : la liste des sous-titres et la correction du sous-titre choisi.
- En haut, toujours visibles : la piste (langue), « Traduire en… » et « Incruster dans la vidéo ».

**Couleur du contour**
- « Contour » : une couleur et une épaisseur, même pour un style qui n'a pas de contour.
- « Texte » : la couleur du texte en un clic.

**Fichiers .srt sans « \N »**
- Une seule ligne par sous-titre dans les .srt et .vtt. Premiere, YouTube ou Aegisub coupent eux-mêmes.

**Qui parle ?**
- Une même voix n'est plus coupée en plusieurs personnes (micro loin, écho, intonation qui change). Sur des dialogues abîmés comme un vlog (bruit, écho, voix loin, compression), le bon nombre de personnes est trouvé 21 fois sur 22, contre 15 avant.
- Après une nouvelle reconnaissance, les noms par défaut sont renumérotés : « Personne 1, Personne 2 », plus « Personne 1, Personne 4 ». Les noms que tu as donnés restent.
- « Personne » est toujours cliquable : choisis une ou plusieurs lignes, puis la personne. Le clic droit sur les lignes marche aussi.

**Typewriter (et tous les styles) fluides à la lecture**
- Le lecteur recalculait toutes les images d'un sous-titre à chaque image de la vidéo, jusqu'à 32 pour Typewriter. Il les garde maintenant.
- En lecture simulée, le temps pris par l'interface à chaque image passe de 36 à 7 ms avec Typewriter, et de 16 à 6 ms avec les autres styles. Avec Typewriter, plus aucune image sautée dans ce test.

**Transcription en français plus précise**
- « Mots à reconnaître » : prénoms, titres, mots rares, séparés par des virgules (par exemple : Loulou, L'Île des souvenirs). Ils sont écrits tels quels et gardés d'un projet à l'autre.
- « Précis » transcrit phrase après phrase, sans traitement par lots, pour moins de mots oubliés. C'est environ deux fois plus lent.
- La détection de la voix est plus sensible : une voix loin du micro ou sous la musique n'est plus sautée.
- Les phrases inventées sur un silence (« Sous-titres réalisés par la communauté d'Amara.org »…) sont retirées.

784 tests réussis ; banc de parité lecteur/export : 67 scènes sur 67 conformes.
