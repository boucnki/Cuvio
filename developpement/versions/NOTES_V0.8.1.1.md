# CutDeck V0.8.1.1 — le flou de visages ne bloque plus la lecture

## Ce qui n'allait pas
Dans la V0.8.1, quand tu activais le flou sur une vidéo où plusieurs personnes passent
(ta vidéo « suivivisage » : 15 fenêtres de flou), le bouton Lecture ne faisait rien.
Ton journal le montre : FFmpeg démarrait puis ne produisait **aucune image**.

Cause : le montage FFmpeg enchaînait un « embranchement » par fenêtre de flou. Avec
FFmpeg 8.1 (celui de ton PC) le temps de préparation double presque à chaque
fenêtre ajoutée : 8 fenêtres passent, 12 mettent 10 s, 15 ne démarrent jamais.
Je l'ai reproduit avec FFmpeg 8.1 puis mesuré.

## Corrigé
- Le montage du flou est réécrit : **une seule coupe** de l'image puis une chaîne
  linéaire. Le temps de préparation ne dépend plus du nombre de fenêtres
  (24 fenêtres : 3,8 s au lieu de « jamais » ; ta vidéo en aperçu : 90 images/s).
- Résultat visuel identique, aperçu = export (écart 2,5 sur 255 avec l'export).
- Nouveau test automatique : un graphe de 24 fenêtres doit démarrer vite.

## À faire
Rien : tes analyses et tes choix de personnes sont conservés.

## Prochaine étape
V0.8.2 : recadrage 9:16 automatique à l'export (suit le visage).
