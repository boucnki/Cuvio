# CutDeck V0.13.7 — Taille des sous-titres et sujet détouré

Deux demandes de Clément, avant la V0.14.

**Taille de tous les sous-titres, depuis le lecteur**
- Clique un sous-titre dans le lecteur : quatre poignées apparaissent aux coins, comme pour un texte.
- Tire un coin : la taille de **tous** les sous-titres change d'un coup (celle du style de la piste). Un sous-titre qui avait sa propre taille suit dans la même proportion.
- Mêmes limites que le réglage « Taille du texte » (40 à 250 %). Un seul Ctrl+Z.
- Le sous-titre reste déplaçable en hauteur en le tirant par l'intérieur.

**Fond vert : sélectionner le sujet, pas la vidéo**
- Sur un clip dont le fond vert est retiré, la boîte de sélection entoure maintenant le **sujet visible**, plus toute l'image.
- La boîte est calculée par FFmpeg avec la même clé que l'export, sur 7 images du clip (une fraction de seconde, en arrière-plan ; la boîte complète s'affiche d'abord).
- Tirer un coin agrandit ou réduit le clip **sans déplacer le sujet** : il reste où il est. Glisser dedans déplace le clip. La poignée de rotation reste au-dessus du sujet.
- En mode rognage, la boîte reprend toute la vidéo.
- Le détourage de personne (IA) garde pour l'instant la boîte complète.
