# CutDeck V0.20.0 — Les transitions, enfin

Demande de Clément : « passe aux transitions, ajoute-en beaucoup plus, et fais en sorte que ça fonctionne : on n'a jamais réussi à les mettre. »

## Pourquoi ça ne marchait pas
- Entre deux plans **entiers** (le cas normal : on pose des rushs complets), l'ancien moteur refusait : « Les clips sont trop courts pour cette transition ». Il voulait des images en plus avant et après chaque plan, et ne voulait jamais en répéter une.
- Il n'y avait que 10 transitions, rendues par une douzaine de mécanismes différents.

## Ce qui change
- **77 transitions**, toutes calculées par FFmpeg dans le **même graphe pour l'aperçu et l'export** : ce que tu vois pendant la lecture, c'est ce qui est exporté.
- Elles se posent **entre deux plans entiers**. S'il manque des images dans la prise, la première image de B (ou la dernière de A) est figée le temps de la transition, comme dans Premiere. Si la prise a de la marge, ce sont les vraies images.
- La transition est centrée sur la coupe par défaut (« Avant la coupe » et « Après la coupe » restent au choix dans ⚙). La durée du montage ne change pas.

## Les familles
- **Fondus** : fondu enchaîné, dissolution douce, au noir, au blanc, rapide, en gris.
- **Fondus créatifs** : flash blanc, fondu par la lumière (les zones sombres passent d'abord), brûlure, dissolution en points, fondu par distance.
- **Glissements, poussées, révélations, fondus glissés** : 4 directions chacun.
- **Volets** : 4 directions, coins, diagonales, tranches, coups de vent.
- **Motifs** : vague, stores, rayures, barres.
- **Cercles et iris** : cercle qui s'ouvre ou se ferme, iris, horloge, ondes.
- **Portes et rideaux**.
- **Formes** : cœur, étoile, losange, spirale.
- **Mosaïques** : damier, mosaïque.
- **Zooms** : zoom avant, zoom traversant, tourbillon.
- **Flous et écrasements** : filé (flou horizontal), écrasement.
- **Effets** : pixellisation, glitch, obturateur cinéma.

## Bibliothèque
- Chaque transition a sa **vignette animée** (au survol), calculée par le même moteur que la timeline : on voit vraiment ce qu'elle fait.
- La recherche, les favoris, le glisser-déposer sur une coupe et ⚙ (durée, alignement) marchent comme avant.

## Claude
- `list_effects` donne les 77 transitions avec leur nom et leur famille, et `add_transition` les pose aussi entre plans entiers.

## Vérifié
- Banc des transitions : chaque transition est posée entre deux plans entiers. L'image du lecteur est comparée à celle de l'export à 30, 50 et 70 % de la transition, avec A avant la transition et B après.
- Cinq transitions tirent leurs points au hasard : la dissolution en points et les quatre coups de vent. Le motif diffère entre l'aperçu (petite image) et l'export (grande image), mais l'effet est le même.
