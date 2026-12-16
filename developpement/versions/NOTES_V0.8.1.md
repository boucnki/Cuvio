# CutDeck V0.8.1 — visages : une ligne par personne

Entraîné sur ta vidéo « suivivisage » : deux personnes, 39 s, changements de plan, la
caméra passe de l'un à l'autre. La V0.8.0 y trouvait 7 « visages ».
Elle trouve maintenant **2 personnes** (+ 1 détection douteuse, regroupée à part).

## Ce qui n'allait pas
- La V0.8.0 suivait les visages seulement par leur position. Quand la caméra passait
  de la femme à l'homme au même endroit de l'image, elle continuait la même ligne : une
  ligne mélangeait les deux personnes.
- Chaque nouvelle apparition de la même personne (après un changement de plan) créait
  une nouvelle ligne.

## Corrigé
- **Reconnaissance des visages** (modèle SFace compact, fourni avec CutDeck, licence Apache 2.0) :
  CutDeck compare les visages entre eux. Une personne n'est jamais confondue avec une
  autre au même endroit, et elle est retrouvée quand elle revient, même avec des
  lunettes de soleil.
- **Une ligne par personne**, avec son temps à l'écran et son nombre d'apparitions.
  Cocher une personne floute toutes ses apparitions.
- Les détections douteuses (objets, reflets, apparitions très brèves) sont réunies sur
  **une seule ligne**, non cochée par défaut.
- **Visage coupé par le bord de l'image** : le flou reste centré sur le vrai visage,
  et sa forme (carré aux coins arrondis) couvre mieux les bords.
- **Mouvement rapide** (la caméra passe vite d'une personne à l'autre) : quand un visage
  sort vite du cadre, le flou le pousse jusqu'au bord au lieu de rester derrière lui.

## À faire
Les analyses faites en V0.8.0 ne sont plus valables : clique « Analyser de nouveau ».

## Mesures sur ta vidéo
- 2 personnes trouvées, aucune ligne qui mélange l'homme et la femme.
- Femme floutée : j'ai vérifié la vidéo exportée image par image (30 par seconde) avec
  un contrôle automatique qui cherche son visage, puis à l'œil aux passages rapides
  (changements de personne). Je n'ai trouvé aucune image où elle est reconnaissable.
- L'analyse prend environ 75 % de temps en plus (reconnaissance des visages) : sur mon
  serveur, 21 s au lieu de 12 s pour ta vidéo de 39 s.

## Suite
V0.8.2 : recadrage auto 9:16 à l'export. V0.8.3 : suivi d'un sujet (texte/image collé).

Validation : 392 tests réussis.
