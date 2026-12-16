# CutDeck V0.17.3 — Écoute d'un clic, catégories simples, sons avec effet

Notes de la V0.17.2 : `developpement/versions/NOTES_V0.17.2.md`.

## Écouter un son : un clic

- Passer la souris sur un son ne le joue plus.
- **Un clic** sur un son l'écoute ; un second clic l'arrête.
- **Double-clic**, Entrée ou glisser sur la timeline : ajoute le son, comme avant.
- Ctrl+clic et Maj+clic sélectionnent sans jouer.
- L'écoute passe par la sortie son que CutDeck garde déjà ouverte. Ton diagnostic montrait un gel de 0,4 à 0,8 s à chaque son écouté : il disparaît.
- Le premier appui sur Lecture ne redemande plus le format de la carte son à Windows (gel de 3,3 s dans ton diagnostic).

## Catégories sans « Mèmes › »

Les mèmes sont rangés avec les autres sons, dans 10 catégories : Impacts & explosions, Transitions, Bruitages, Réactions, Mèmes, Voix, Jeux vidéo & applis, Interface & clics, Suspense & musiques, Jingles.
- Tous les whoosh (synthèse et mèmes) sont dans **Transitions**.
- Les annonces Kenney et les voix des mèmes sont réunies dans **Voix**.
- La catégorie « Sons de synthèse » disparaît : chaque son va dans sa catégorie.
- Chercher « meme » trouve toujours tous les mèmes.

## Poser un son avec un effet

En bas de l'onglet Sons, une liste « Sans effet » permet de choisir un effet posé sur la vidéo **en même temps que le son** :
- trois nouveaux effets : **Secousse**, **Flash** et **Zoom dramatique** (zoom éclair très serré sur le visage, bords assombris) ;
- ainsi qu'Impact, Zoom brutal, Punch-in, Zoom rebond, Zoom sur le visage, Dun dun DUN, Moment de vérité, Glitch, Stroboscope et Moment gênant.

Le son choisi remplace le bruitage de l'effet et il est posé en entier. Tout s'annule d'un seul Ctrl+Z. Le réglage reste en place pour les sons suivants : remets « Sans effet » pour poser les sons seuls.
Clic droit sur un son › **Poser avec un effet** fait la même chose pour un seul son.
S'il n'y a pas de vidéo à cet endroit, le son est posé seul.

Les trois effets sont aussi dans le panneau des effets combinés (famille Punch).

## À tester

1. Onglet Sons : clique sur quelques sons, vérifie que le son part vite et que le survol ne joue plus rien.
2. Choisis « + Secousse », puis double-clique un vine boom avec la tête de lecture sur une vidéo. Recommence avec « + Zoom dramatique » sur un plan où on voit un visage.
3. Ctrl+Z : le son et l'effet partent ensemble.
