# CutDeck V0.10.5 — Effets selon le clip sélectionné, voix sous l'eau

**Plus de choix « tête de lecture / clip entier » : CutDeck décide selon le clip sélectionné.**
- **Ambiances** (VHS, Cinéma, Sous l'eau, Flashback, Ken Burns, Zoom sur les temps, Alterné sur les temps) : elles couvrent **tout le clip sélectionné, et lui seul**. Sans sélection, c'est le clip sous la tête de lecture.
- **Effets ponctuels** (Punch, Zooms, Glitch, Censure…) :
  - la tête de lecture est dans le clip sélectionné : l'effet démarre à la tête de lecture et ne déborde pas du clip ;
  - elle est ailleurs : l'effet démarre au début du clip sélectionné ;
  - rien n'est sélectionné : l'effet démarre à la tête de lecture et continue sur les clips suivants si besoin.

**Zoom sur les temps / Alterné sur les temps** : corrigé. Quand la musique était sélectionnée avec le clip, le zoom partait sur la piste son au lieu de l'image. Les pulsations sont aussi un peu plus marquées.

**Ken Burns** : refait.
- Il est plus visible : +22 % de zoom avec un déplacement.
- Il ne montre plus de bord noir pendant le mouvement.
- Il couvre tout le clip, et son sens change d'un clip à l'autre.

**Sous l'eau** : la voix aussi passe sous l'eau (son étouffé et ondulant), avec des bulles au début. L'effet « Voix sous l'eau » existe aussi seul, dans la nouvelle rubrique *Audio* de « + Ajouter un effet ». L'intensité règle l'étouffement.

**« Préparation lecture fluide » plus rapide sur les cartes NVIDIA** : la vidéo est maintenant décodée, réduite et réencodée entièrement par la carte graphique. Si ça ne marche pas sur un fichier, CutDeck repasse automatiquement à l'ancienne méthode. Le diagnostic note le temps mis.

**Zoom sur le visage / Zoom vers un point** : le lecteur montre maintenant exactement le même cadrage que l'export (il y avait jusqu'à 1,5 pixel d'écart).
