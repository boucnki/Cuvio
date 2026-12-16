# CutDeck V0.9.1 — Animations collées à l'image

Les images-clés (position, zoom, rotation, opacité, couleurs, volume) restent attachées aux mêmes images de la vidéo, quoi que vous fassiez au clip :

- **Couper un clip animé** ne casse plus le mouvement : un zoom lent continue à la même vitesse de part et d'autre de la coupe (avant, chaque morceau repartait en douceur).
- **Rogner puis rallonger** un clip redonne l'animation d'origine (avant, la partie rognée était perdue et l'animation devenait plate). Ça marche aussi après avoir enregistré et rouvert le projet.
- **Changer la vitesse** garde l'animation sur les mêmes images.
- **Suppression des silences / accélération** : même chose, le mouvement reste continu entre les morceaux.
- **Lecteur** : quand la lecture démarre au milieu d'une animation douce, le lecteur suit maintenant exactement la même courbe que l'export.
- Un morceau coupé peut être animé sans point visible (les points sont avant ou après lui) : l'inspecteur l'indique (« Animation continue de part et d'autre de la coupe ») et « Effacer » fonctionne.

Les projets existants s'ouvrent sans changement.
