# CutDeck V0.9.0.1 — Lecture et espaces vides

- **La lecture ne démarrait plus après quelques coupes** (surtout sur une longue vidéo 4K de téléphone) : le lecteur décodait toute la vidéo jusqu'au dernier morceau coupé avant d'afficher la première image (24 s et plus, parfois jamais). Les morceaux d'une piste sont maintenant lus bout à bout : la première image arrive tout de suite (mesuré : 6,4 s → 0,4 s avec 56 coupes, 2 min de vidéo), et la lecture est plus légère avec beaucoup de coupes.
- **Suppr sur un espace vide** : cliquez dans l'espace entre deux clips (il s'entoure en bleu), puis Suppr : les clips suivants de la piste reculent et se collent au précédent. Un seul Ctrl+Z pour annuler.

Toujours dans cette version : tout ce qui a été corrigé en V0.9.0 (lecteur = export).
