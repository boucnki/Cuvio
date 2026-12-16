# CutDeck V0.4.9.4.1 — le mot clé grossit quand il est prononcé

Correction de la 0.4.9.4 : le mot clé était déjà gros dès l'apparition de la
phrase, ce qui donnait une impression bizarre.

## Ce qui change
- Le mot clé apparaît **à taille normale**, puis **grossit au moment où il est
  prononcé** (≈ 0,16 s, avec un petit rebond), et reste gros jusqu'à la fin de
  la phrase.
- La graisse et l'italique du mot clé (si réglés) s'activent aussi à ce moment-là.
- Les autres mots de la ligne rétrécissent en même temps si « autres mots »
  est réglé (style Podcast).
- Le style **Emphasis** utilise ce comportement par défaut.
- Nouvelle case **Grossit** dans le panneau Style (à côté de « Mot clé ») :
  - cochée : le mot clé grossit quand il est prononcé ;
  - décochée : il est gros dès l'apparition (comportement de la 0.4.9.4).

## À tester
1. Style **Emphasis** : le mot clé est petit, passe en jaune puis grossit quand il est dit.
2. Décocher **Grossit** : il est gros dès le début.
3. Style Clean + Mot clé 200 % + **Grossit** : même effet, en blanc.
4. Exporter : l'aspect doit être identique au lecteur.

Notes précédentes : `developpement/versions/NOTES_V0.4.9.4.md`.
