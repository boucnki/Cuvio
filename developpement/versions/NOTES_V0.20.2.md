# CutDeck V0.20.2 — Transitions dans un même plan

Retour de Clément sur la V0.20.1 : « beaucoup de transitions ne s'appliquent pas, genre volet, iris, fondus créatifs ».

## Ce qui se passait
Le diagnostic montre que toutes les transitions ont bien été posées et rendues. Elles étaient sur **un seul rush coupé en deux** (à 15 min 07 s) : de part et d'autre de la coupe, c'est la même prise qui continue. Un fondu, un volet ou un iris mélange deux images, et ici les deux images étaient identiques, donc on ne voyait rien. C'est la même chose dans Premiere ou CapCut. Les transitions de mouvement (tourbillon, zoom punch) se voyaient parce qu'elles bougent l'image elle-même.

Entre deux plans différents, volets, iris et fondus s'affichent normalement : c'est vérifié par le banc à 30, 50 et 70 %.

## Changements
- **Coupe dans un même plan** : chaque côté garde maintenant ses propres images. A s'arrête sur sa dernière image et B part de sa première, au lieu de lire tous les deux la suite de la prise. Le passage reste discret, mais il n'est plus totalement invisible.
- **Avertissement** : quand on pose un fondu, un volet ou une forme dans un même plan, la barre d'état le signale et propose une transition Lumière ou Mouvement rapide, qui se voit toujours. Claude reçoit le même avertissement et choisit en conséquence.
- **« Placez la tête de lecture sur une coupe »** : ce message n'apparaît plus quand la coupe visée est évidente, c'est-à-dire quand il n'y a qu'une coupe dans la séquence ou qu'un clip est sélectionné. La transition se pose sur cette coupe, même si la tête de lecture est ailleurs.

## Pour tester
Mettre deux rushs différents bout à bout, puis essayer volets, iris et fondus créatifs sur la coupe.
