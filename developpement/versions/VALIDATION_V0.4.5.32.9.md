# Validation CutDeck V0.4.5.32.9 — Sélection stable

- catalogue : **10 transitions, 4 familles, 0 transition lourde** ;
- paquets créatifs distribués : **0** ;
- migration de Blur, Shake II, Whip Pan, Zoom, Distorsion, souris, confettis et
  montgolfière vers Fondu enchaîné : **PASS** ;
- protection du callback détruisant `TransitionGraphicsItem` : **PASS** ;
- compilation Python : **PASS** ;
- cadenceur 24/25/30/50/60 et 29,97/59,94 : **PASS**, aucun trou ni doublon ;
- conservation de chaque type stable à la réouverture : **PASS** ;
- exports réels des dix transitions : **PASS**, H.264 640×360 25 fps.

Le test d'interface PySide6 et la mesure du premier démarrage FFmpeg doivent être
confirmés sur le PC Windows ayant produit le diagnostic V32.7.
