# CutDeck V0.12.2 — Titre derrière la personne

**Nouveau : un titre peut passer DERRIÈRE la personne** (l'effet « texte derrière le sujet »).
1. Sélectionne le clip, onglet IA › Détourage.
2. Fond : **Fond d'origine (pour un titre derrière)**. L'image ne change pas : CutDeck garde seulement la silhouette. Tu peux aussi garder un fond flou, de couleur ou transparent.
3. Clique « Détourer la personne ».
4. Ajoute ton titre par-dessus, puis, dans son inspecteur (section position), coche **« Derrière la personne »**.

Le titre passe derrière la personne et reste devant le décor. Ça suit ses mouvements, image par image. Le lecteur et l'export donnent la même image (banc de parité).

Bon à savoir :
- Les autres titres (non cochés) et les sous-titres restent devant tout.
- Si aucun clip détouré n'est sous le titre, l'inspecteur le signale et le titre reste devant.
- Pendant un titre « derrière », le lecteur calcule l'image en direct (pas de rendu d'aperçu sur ce passage).

**Toujours valable depuis la V0.12.1 :** si tu ne l'as pas encore fait, relance INSTALLER_CUTDECK.bat une fois. Il ajoute le détourage sur la carte graphique.

664 tests réussis, banc de parité 65/65.
