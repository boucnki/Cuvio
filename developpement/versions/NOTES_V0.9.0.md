# CutDeck V0.9.0 — Fondations : lecteur = export

Nouveau banc de test qui compare automatiquement l'image du lecteur et l'image exportée (19 scènes : titres, sous-titres, couleurs, recadrage, images-clés, vitesse, fondus, transitions, LUT, photo animée, cadrage sur le sujet, flou de visage). Il a trouvé et fait corriger :

- **Titres animés à l'export** : avec Pop, Zoom, rebonds ou une échelle animée, le titre exporté restait bloqué à ~82 % de sa taille après l'animation. Corrigé.
- **Minutage des animations à l'export** : les titres animés et les photos animées étaient calés au 1/25 s (images doublées à 30 i/s). Chaque image a maintenant son instant exact.
- **Vidéos de téléphone à l'export** : l'image exportée était en avance d'une image et la toute première image du clip était perdue. Corrigé (même image que dans le lecteur).
- **Cadrage qui suit le sujet** : le lecteur et l'export montraient le cadre à une demi-image d'écart sur les mouvements rapides. Corrigé.
- **Tête de lecture** : elle se pose toujours sur une image ; entre deux images, le lecteur montrait l'image suivante alors que l'export et la coupe prenaient l'image en cours.
- **Lecteur** : image décalée d'un demi-pixel et gris légèrement magenta. Corrigé (même coût).
- **Recadrage** : arrondi au pixel près, le lecteur ne décale plus l'image recadrée.

Pour les développeurs : `python developpement/dev/banc_parite.py` (option `--video` pour les scènes avec un visage).
