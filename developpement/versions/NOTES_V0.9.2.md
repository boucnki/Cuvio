# CutDeck V0.9.2 — Courbes d'animation et annulation

**Nouvelles courbes** (liste « Interpolation » des points d'animation, clips et textes) :
- **Accélère** (départ lent), **Ralentit** (arrivée lente), **Lent – rapide – lent**, chacune en léger / normal / fort.
- Toujours disponibles : Douce, Linéaire, Fixe.
- Le lecteur et l'export suivent exactement la même courbe (vérifié sur la position, le zoom, l'opacité).

**Un glissement = un seul Ctrl+Z** : déplacer lentement un curseur de style de texte (taille, contour, ombre…) créait une étape d'annulation à chaque pause (8 étapes pour un seul geste). Maintenant tout le geste s'annule d'un coup. Deux clics séparés restent deux étapes ; couper, supprimer, etc. ne sont jamais regroupés.
