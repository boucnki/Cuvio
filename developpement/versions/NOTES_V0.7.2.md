# CutDeck V0.7.2 — stabilisation testée sur de vraies vidéos

Tu avais raison : la V0.7.1 ne changeait rien sur tes vidéos. Je l'avais validée sur des
vidéos de test fabriquées, pas sur de la vraie vidéo à la main. Cette version est mesurée
sur tes deux clips (stabFaible et stabFort).

## Corrigé
- **L'analyse suivait ta personne au lieu de la caméra.** Elle regarde maintenant les bords
  de l'image (le fond) ; si le fond a trop peu de détails, elle repasse sur toute l'image.
- **Lissage trop court.** Douce = 0,8 s, Forte = 1,8 s (avant 0,35 s et 1,2 s).
- **Plus de rotation.** Elle était imprécise et prenait de la marge pour rien : tout le bord
  caché sert maintenant aux déplacements.
- **Nouveau mode « Maximale »** pour les gros tremblements (zoom jusqu'à 150 %).
  « Forte » va jusqu'à 130 %, « Douce » jusqu'à 112 %.
- **Message honnête** après l'analyse : zoom appliqué et part du tremblement réellement
  supprimée, avec un conseil si le mouvement est trop ample pour le mode choisi.

## Mesures sur tes vidéos (mouvement vertical du fond, px par image, plus bas = mieux)
- stabFaible : 1,17 → 0,45 (Douce) → 0,36 (Forte).
- stabFort : 6,3 → 5,7 (Douce) → 4,3 (Forte) → 2,8 (Maximale).
Le rebond de stabFort (environ ±14 % de la hauteur) est plus grand que ce qu'un recadrage
raisonnable peut cacher : il reste du mouvement, même en Maximale.

## À faire
Tes analyses faites en V0.7.1 ne sont plus valables : recliquer « Stabiliser le clip ».

Validation : 380 tests réussis + export réel sur stabFaible et stabFort.
