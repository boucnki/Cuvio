# CutDeck V0.18.4 — Export : fini l'image écrasée en bandes

Notes de la V0.18.3 : `developpement/versions/NOTES_V0.18.3.md`.

## Le problème

Dans ton export « claudeM3 », 5 plans sur 7 sortaient écrasés dans une bande au milieu de l'image, avec du noir au-dessus et en dessous. L'aperçu de CutDeck, lui, était juste. On voyait déjà ce défaut sur quelques plans de « Montage Claude 2 ».

Ce n'était ni le montage de Claude, ni un réglage des clips : c'était un bug de l'export de CutDeck.

## La cause

Tes vidéos de téléphone sont filmées tenues droites. Le fichier contient une image couchée, avec l'indication « à tourner ». Pendant l'export, CutDeck réduit les rushs 4K sur la carte graphique, au plus 2 par morceau : c'est pour ça que certains plans sortaient justes et d'autres non, même s'ils venaient du même rush.

Pour ces plans, CutDeck se trompait de sens au moment de calculer la taille réduite. L'image debout était tassée dans un format paysage, puis tournée.

Le calcul prend maintenant le bon sens. Un test vérifie qu'une vidéo tournée ressort en portrait, sans bandes noires.

## Ce qui ne change pas

- La couleur automatique : tu la trouvais bien.
- Le premier essai d'export de claudeM3 a échoué avec « Médias introuvables », parce que le disque D: n'était pas lisible à ce moment-là. Le second essai a marché. Avant d'exporter, vérifie que le disque est bien branché.

## À essayer

Ouvre ton projet et réexporte claudeM3, sans rien toucher au montage. Les plans doivent sortir plein écran du début à la fin.
