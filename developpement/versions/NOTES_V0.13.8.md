# CutDeck V0.13.8 — Sous-titres plus harmonieux

Retour de Clément : lecture qui chute avec les sous-titres animés, sous-titres sur plusieurs lignes « bugués », et envie de choisir où couper les lignes (« positif » seul sur une ligne).

**Lignes mieux coupées**
- Avant : les mots étaient posés ligne après ligne jusqu'à ce que ça déborde, d'où « RÉGLER EN / DÉCIDANT D'ÊTRE / POSITIF. » avec un mot seul à la fin.
- Maintenant : quand un sous-titre est trop large, CutDeck garde le plus petit nombre de lignes et choisit la coupe la plus harmonieuse : lignes de largeurs proches, jamais de mot seul à la fin si on peut l'éviter, coupe après une ponctuation ou avant « et / mais / qui », jamais après « le / de / pour… ». Ici : « RÉGLER / EN DÉCIDANT / D'ÊTRE POSITIF. ».
- Avec un mot clé qui grandit (Emphasis, Surligneur…), les lignes étaient recalculées à chaque étape de l'animation : les mots sautaient d'une ligne à l'autre. Les lignes sont maintenant décidées une fois par sous-titre, avec la taille la plus grande du mot clé. Sur ton projet, 16 sous-titres sur 40 sautaient ; plus aucun.

**Choisir les retours à la ligne (onglet Texte)**
- Place le curseur dans un mot du texte :
  - « ↵ Mot à la ligne du dessous » : ce mot (et les suivants) passe à la ligne du dessous. Exemple : curseur sur « être » → « être positif » restent ensemble.
  - « ⤴ Mot à la ligne du dessus » : il revient à la fin de la ligne du dessus.
  - « ⚖ Lignes automatiques » : efface les coupes faites à la main (sur les sous-titres choisis, ou tous si aucun) ; CutDeck équilibre.
- Un retour à la ligne choisi est gardé tel quel (une ligne vraiment trop large est seulement recoupée). Les .srt restent sur une ligne.

**Lecture plus fluide**
- Mesuré sur ton projet (4K vertical, mêmes sous-titres et animations, lecture simulée) : le temps passé par l'interface à chaque image passe de 15 à 8 ms au démarrage à froid, et de 7,4 à 3,1 ms quand les images sont prêtes.
- Cause : à chaque image, CutDeck recalculait la signature du style des sous-titres 28 fois et refaisait la liste des sous-titres à préparer 30 fois par seconde. C'est maintenant fait une fois par image, et la préparation toutes les 150 ms.
- Le dessin lui-même d'un sous-titre animé (balayage jaune, pop) reste fait en arrière-plan : après un changement de style, les premières secondes peuvent encore demander un peu de temps avant d'être prêtes.
