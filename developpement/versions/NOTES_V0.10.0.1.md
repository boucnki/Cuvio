# CutDeck V0.10.0.1 — Correctifs des effets

**Crash au clic sur un clip avec un effet** : corrigé.
- En affichant le clip, le panneau recochait la case de l'effet, ce qui créait une modification invisible. La timeline se reconstruisait alors sous la souris, d'où le plantage.

**Ctrl+Z** : chaque appui annule de nouveau une vraie action.
- Les actions qui ne changent rien ne créent plus d'étape d'annulation : clic sur un clip sans le déplacer, case recochée, flèche en bout de pile. Avant, il fallait parfois appuyer plusieurs fois sans rien voir se passer.

**Flèches ▲▼** :
- elles n'apparaissent plus qu'à partir de deux effets, car elles servent à changer l'ordre de la pile ;
- ▲ est grisée sur le premier effet, ▼ sur le dernier.

L'ordre change le rendu quand plusieurs effets sont combinés : chaque effet s'applique sur le résultat de ceux du dessus.

Le reste est identique à la V0.10.0 (voir `developpement/versions/NOTES_V0.10.0.md`).
