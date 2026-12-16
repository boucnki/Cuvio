# CutDeck V0.19.6 — Faux multicam, qui parle reconnu à la voix, rires

Demande de Clément après la V0.19.5 : faire maintenant le faux multicam, la reconnaissance de qui parle par la voix et les rires (prévus après la V1.0).

## Faux multicam (une seule caméra)
- **Séquence › Faux multicam (une seule caméra)…** (aussi au clic droit dans Médias) : une interview, un podcast ou un vlog filmé avec un seul appareil devient une séquence multicam dont les angles sont des **cadrages** de la même image :
  - un **plan large** (l'image entière) ;
  - un **plan serré par personne** (visage centré, les yeux au tiers haut, comme un cadreur) ;
  - une seule personne : un plan moyen et un serré ; si elle est déjà filmée de près, un « punch-in » de 30 % au moins, comme dans les vlogs.
- Les visages sont trouvés automatiquement (détecteur YuNet déjà fourni), chaque personne gardée à sa place dans l'image.
- Le cadrage ne pousse pas jusqu'au flou : environ 1,8× au plus pour une source HD dans une séquence HD, jusqu'à 2,4× pour une source 4K.
- Ensuite, montage automatique selon qui parle (Posé, Normal ou Dynamique au choix), puis retouches comme une vraie séquence multicam : touches 1 à 9, vue des angles (les vignettes montrent chaque cadrage), Autre version.

## Qui parle, reconnu à la voix
- Le montage automatique « parole » reconnaît maintenant **les voix** du son principal (empreintes de voix CAM++, déjà utilisé par « Qui parle ? »), sans transcription.
- **Faux multicam** : chaque voix est rattachée à la personne dont la bouche bouge quand elle parle. Une voix sans bouche visible, comme un intervieweur hors champ, passe sur le plan large.
- **Vraies caméras** : chaque voix est rattachée à la caméra dont le micro l'entend le plus fort par rapport aux autres ; avant, il fallait des micros très différents. Si CutDeck reconnaît les voix sans savoir qui filme qui, il coupe au moins quand la voix change.
- Sur le dialogue d'essai à trois voix : 3 voix trouvées, environ 85 % des moments attribués à la bonne personne, même avec un son « de vlog ».

## Rires
- Les rires sont reconnus par **YAMNet** (Google, classes AudioSet « rire », « gloussement », « petit rire »… ; licence Apache-2.0, 5 Mo, fourni avec CutDeck, calcul sur le processeur).
- Pendant un rire, le montage passe sur le **plan large**, ou sinon sur la réaction d'une autre personne. Le message du montage dit combien de rires ont été trouvés.
- Essais : le rire du pack de sons est trouvé à moins d'une seconde près, même par-dessus de la parole ; aucune fausse alerte sur la parole seule (interview, dialogue d'essai) ni sur la musique du concert.

## Claude
- `create_multicam` avec **une seule vidéo** crée un faux multicam, monté selon qui parle (rythme normal par défaut).
- Le résultat de `auto_multicam` donne le nombre de voix reconnues et les rires (début et fin).

## À savoir
- Le faux multicam suppose un plan fixe (trépied) : une personne qui se déplace beaucoup peut sortir de son cadrage serré.
- Tout est calculé sur le PC, rien n'est envoyé.
