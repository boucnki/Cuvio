# CutDeck V0.16.5 — Clôture de la V0.16

Notes de la V0.16.4 : `developpement/versions/NOTES_V0.16.4.md`.

## Export de MM4 en échec

La séquence avait pris la fréquence **27,35 i/s** : c'est la moyenne d'une vidéo de téléphone à fréquence variable (un téléphone à 30 i/s qui perd des images dans le noir). Avec cette fréquence, aucune coupure de morceau ne tombait pile sur une image : l'export rapide en morceaux était abandonné, et l'export d'un seul bloc ouvrait **94 décodeurs HEVC à la fois**, ce qui échouait.
- Une fréquence de téléphone loin de tout standard prend maintenant le standard juste au-dessus (27,35 → 29,97 i/s) pour les nouvelles séquences.
- **Ton projet actuel (27,35 i/s) s'exporte quand même en morceaux** : les coupures acceptent une image à moins d'une microseconde. Vérifié ici à 27,35 i/s : export en 6 morceaux, nombre d'images exact.

## Fond flou dans le montage normal

- Un rush **dans l'autre sens** (paysage dans un montage vertical, ou l'inverse), posé sur la piste vidéo du bas, arrive **entier, au milieu, sur un fond flou de lui-même**, comme dans le montage musique.
- Sur les pistes du dessus (incrustations), rien ne change.
- Se coupe et se remet dans **Montage › Fond flou automatique (rushs d'un autre format)** ; le choix est gardé.
- Pour des clips déjà posés : Effets › Fond flou, comme avant.
- Coût à l'export mesuré : environ +20 % sur ces plans.

---

## Bilan de la V0.16

- **Montage sur la musique** : coupes sur le premier temps (grosse caisse), tempo exact, ralentis, parties de la musique, titres d'ouverture et de fin, sourires, flashs et fondus, photos animées, fond flou pour les rushs d'un autre format, format du montage = majorité des rushs.
- **Paroles** : cherchées en ligne (LRCLIB) puis calées ligne par ligne sur l'écoute de la chanson, refrains compris.
- **Export** : de 38 min à 5 min 46 pour 3 min 30 de montage 4K chez toi. Le montage est en pause pendant l'export, un morceau en échec est refait au processeur, le son est limité à −1 dB.
- **Lecture** : plus de chargement sans fin sur les plans 4K courts, son sans raccords, son de Windows préparé au lancement.
- **Outils** : musique sous la voix, harmoniser les couleurs, meilleurs moments d'après la parole, sous-titres sur les temps.

---

## À tester

1. **Réexporter MM4** (même projet) : il doit aller au bout. Note la durée.
2. Nouveau projet vertical : glisser un rush paysage dans la timeline → au milieu, sur fond flou. Essayer avec Montage › Fond flou automatique décoché.
3. Envoie le diagnostic complet après (menu Diagnostic).
