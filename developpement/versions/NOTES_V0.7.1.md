# CutDeck V0.7.1 — stabilisation corrigée

## Corrigé
- **La stabilisation n'avait presque aucun effet sur une vraie vidéo filmée à la main.**
  Ton diagnostic le montrait : le zoom automatique était au maximum (8 % et 15 %). Dans
  ce cas, l'ancienne version réduisait toute la correction, tremblements compris, et il ne
  restait quasiment rien.
  Maintenant, CutDeck suit les grands mouvements (marche, panoramique) et enlève quand même
  les petites secousses. Il adapte la force du lissage à chaque moment pour rester dans le
  bord caché par le zoom, toujours sans bandes noires.
  Sur une vidéo test « marche + secousses » : tremblements divisés par 9 et rotation par 13
  (avant : à peine 1,3 fois moins).
- Tes analyses déjà faites restent valables : il suffit de recliquer « Stabiliser le clip ».

## Rappel de la V0.7.0
Stabilisation Douce / Forte (panneau Outils IA du clip), zoom automatique, avant/après dans
le lecteur, Retirer, Ctrl+Z. Correction du décalage des pistes au dézoom vertical.

Validation : 377 tests réussis + essais réels (vidéo secouée et vidéo « marche »).
