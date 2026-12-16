# CutDeck V0.13.5 — Son de la voix

Avec les correctifs de tes retours sur la V0.13.4. Contient aussi les V0.13.0 à V0.13.4.

## Son de la voix (Outils IA › « Son de la voix »)
Ces actions s'appliquent aux clips sélectionnés, ou à tout le montage si rien n'est sélectionné. Chacune s'annule d'un seul Ctrl+Z.

**Voix propre**
- Choisis l'intensité (Léger, Normal ou Fort), puis clique sur « Appliquer la voix propre ».
- La chaîne : débruitage, égaliseur voix (moins de « boue », plus de présence), expandeur (le bruit baisse entre les phrases), de-esser (les « s » sifflent moins), compresseur et limiteur.
- « Analyser » écoute la voix (1 min par clip). S'il trouve un ronflement électrique à 50 ou 60 Hz, il coche « Anti-ronflement ».
- « Avancé » permet d'activer ou non chaque étape.
- Mesuré sur une voix avec un ronflement à 50 Hz : il baisse de plus de 20 dB. Le son du lecteur est identique à celui de l'export.

**Musique sous la voix**
- « Baisser la musique sous la voix » pose des images-clés de volume sur la musique et les sons de fond : −15 dB pendant qu'on parle, avec une descente et une remontée de 0,8 s. Les deux valeurs sont réglables.
- Les passages parlés sont pris dans les sous-titres. Sans transcription, CutDeck les trouve lui-même dans les clips de voix.
- Les images-clés sont visibles sur la timeline : la courbe de volume s'affiche en orange sur le clip, et chaque point se déplace ou se supprime. « Retirer » remet la musique à son volume.
- Mesuré à l'export : la musique baisse de 15 dB, et le son du lecteur est identique.

**Volume perçu**
- « Égaliser le volume » mesure le volume perçu de chaque clip (en LUFS, la mesure de YouTube et des plateformes) et règle son gain : voix à −16 LUFS, musique à −24 LUFS.
- Le gain d'un clip est limité à +6 dB. Si une voix reste trop faible, CutDeck le dit.

**Vumètre**
- À droite du lecteur : niveau gauche et droite, crête retenue 1,5 s, voyant rouge si le son sature (un clic l'éteint).
- Il suit le son entendu, pas celui préparé à l'avance.

## Correctifs (tes retours)
- **Transcription et style dans le même onglet** : la transcription tient sur trois lignes en haut, les styles prennent le reste. Le deuxième onglet, « Texte », garde la liste.
- **Couleur du contour** : un vrai bouton « Couleur… » à côté de « Contour », avec l'épaisseur. « Toutes les couleurs » propose aussi « Contour », même pour un style qui n'en a pas.
- **Typewriter en 4K** : ton projet est en 2160×3840, et chaque image de sous-titre était dessinée en 4K puis réduite 8 fois pour l'aperçu. Les sous-titres du lecteur sont maintenant dessinés à deux fois la taille affichée, avec 4 à 16 fois moins de pixels, et les 3 prochaines secondes sont préparées d'avance. Le rendu exporté ne change pas.
- Le diagnostic note maintenant la durée de rendu des sous-titres pendant la lecture, pour vérifier chez toi.

Tous les tests réussissent ; banc de parité lecteur/export : 67 scènes sur 67 conformes.
