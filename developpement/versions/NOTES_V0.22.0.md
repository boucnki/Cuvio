# CutDeck V0.22.0 — Transitions professionnelles

**13 décembre 2026 · demande de Clément : « ajoute tout ça, sauf le 3D »**

Il y a maintenant **120 transitions** (94 avant). Comme les autres, elles se posent entre deux plans entiers et donnent la même image dans le lecteur et à l'export.

## Nouvelles transitions
- **Morph cut (raccord invisible)** : comme dans Premiere. Pour une interview où l'on a coupé une phrase, les images entre les deux plans sont inventées pour que le saut ne se voie pas.
- **Mise au point** : A devient flou, puis B revient net.
- **Zoom arrière** : A recule et rapetisse, B se pose dessous.
- **Zoom dans un détail** : on plonge vers un point de A (un œil, un objet). Le point se règle dans Propriétés de la transition, en double-cliquant dessus.
- **Glissements élastiques** (4 directions) : le plan dépasse un peu sa place, puis revient.
- **Rampe de vitesse** : A ralentit avant la coupe, puis B accélère jusqu'à sa vitesse normale.
- **Rétro** (nouvelle famille) : séparation RVB, VHS, saut de pellicule, datamosh.
- **Matières** (nouvelle famille) : encre, fumée, coup de pinceau, papier déchiré.
- **Écran partagé** (3 bandes qui arrivent en décalé) et **tuiles qui se retournent**.
- **Déformations** (nouvelle famille) : kaléidoscope, miroir, objectif déformant, goutte d'eau.
- **Révélations** (nouvelle famille) :
  - **Passage derrière le sujet** : B arrive derrière la personne du plan A, qui reste devant puis s'efface. Il faut d'abord détourer le plan A (IA > Détourer). Sans détourage, c'est un simple glissement.
  - **Révélation par un texte** : B apparaît dans les lettres, puis on plonge dedans. Le texte se règle dans Propriétés.
  - **Révélation par un logo** : la même chose avec ton image (un PNG transparent est conseillé).

## Son automatique des transitions
Chaque transition pose un son sur une piste audio libre, avec son moment le plus fort calé sur la coupe :
- un whoosh pour les mouvements et les glissements ;
- un déclic pour les flashs ;
- un grésillement pour les glitchs et le rétro ;
- un souffle doux pour les lumières.

Les fondus restent silencieux. Un seul Ctrl+Z enlève la transition et son son. Pour couper ce réglage : **Montage > Automatismes > Son automatique des transitions**. Claude pose aussi le son, sauf s'il indique `sound=false`.

## Vérifié
- Les 120 transitions : image du lecteur comparée à celle de l'export à 30, 50 et 70 %.
- Le morph cut, le datamosh et les révélations sont calculés sur une image de travail fixe, puis agrandis. Ils sont donc rapides même en 4K et identiques dans le lecteur et à l'export.
