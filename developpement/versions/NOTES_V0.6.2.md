# CutDeck V0.6.2 — espace de travail et dézoom vertical

## Nouveau
- **Espace de travail** (comme Premiere) : place la tête de lecture, appuie sur **A** pour
  fixer le début, déplace-la, appuie sur **Z** pour fixer la fin. Une bande bleue avec
  deux repères jaunes apparaît sur la règle de la timeline.
  - Seulement A : de ce point jusqu'à la fin du montage. Seulement Z : du début à ce point.
  - A placé après la fin (ou Z avant le début) remplace l'autre repère.
  - **Ctrl+Maj+X** retire l'espace de travail et revient à la normale.
  - Annuler / Rétablir fonctionnent ; l'espace est enregistré avec le projet.
  - Menu Montage : les trois commandes y sont aussi.
- **Export de l'espace de travail** : dans la fenêtre d'export, « Espace de travail
  (début → fin) » est choisi d'office quand il existe. Sous-titres et titres suivent.
- **Dézoom vertical** : nouvelle barre verticale à droite de la timeline (comme
  Premiere). Descends-la pour réduire la hauteur des pistes : on peut maintenant
  descendre jusqu'à 30 % (avant 55 %) et voir toutes les pistes. Les boutons de piste
  passent sur une ligne quand elles sont petites. « Toutes pistes » et Alt+molette
  fonctionnent toujours.

## Validation
368 tests réussis (dont ceux de l'espace de travail et du dézoom) + captures de la
timeline à 100 % et 30 %.
