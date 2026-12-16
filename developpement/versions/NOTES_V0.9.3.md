# CutDeck V0.9.3 — Clôture des fondations : longs montages stables

Mesuré sur une vidéo de 30 min coupée 150 fois, une vidéo de téléphone 4K de 15 min, et une vidéo de 65 min.

**Lecture après beaucoup de coupes**
- La lecture démarre tout de suite : 1re image en **0,4 s** au lieu de 7 s (30 min, 100 coupes). Sur la 4K de téléphone, on était à 26 s.
- Le son se prépare en 0,1 s au lieu de 2 à 7 s : un seul décodeur pour tout le fichier, au lieu d'un par clip.
- Les petits clics de son au début des clips ont disparu (le son était relu à chaque coupe avec un léger raté). Chaque clip tombe maintenant à l'échantillon près.

**Export des longs montages**
- Avec 100 coupes, l'export d'une vidéo 1080p dépassait 6 Go de mémoire et s'arrêtait. Il reste maintenant sous **0,3 Go**, même avec 300 coupes.
- Au-delà d'environ 350 clips, l'export ne pouvait plus démarrer sous Windows, parce que la ligne de commande était trop longue. C'est corrigé : un seul fichier d'entrée par vidéo.
- Plus juste à l'image près : l'export montrait parfois l'image suivante au début d'un clip (environ un clip sur deux sur les vidéos de téléphone). Il est maintenant identique au lecteur.
- Un trou entre deux clips est bien noir à l'export : la dernière image du clip précédent n'y reste plus affichée.

**Montage plus fluide**
- Une coupe sur un montage de 150 clips prend ~0,35 s au lieu de ~0,75 s. Les panneaux ne sont plus reconstruits trois fois et l'image du lecteur n'est plus calculée deux fois.

**Diagnostic**
- Le ZIP de diagnostic contient maintenant **MESURES-LECTURE.txt**. On y trouve, pour chaque lecture et chaque saut :
  - le temps de la 1re image ;
  - la cadence (images/s) ;
  - les images perdues ;
  - le temps d'affichage après un saut ;
  - la mémoire utilisée.
- Une image annulée parce que la lecture démarre n'est plus comptée comme une erreur.
