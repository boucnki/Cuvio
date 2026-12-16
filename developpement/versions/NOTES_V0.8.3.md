# CutDeck V0.8.3 — Suivi de sujet

Nouveau : dessinez un rectangle dans le lecteur autour d'un objet ou d'une personne, CutDeck le suit, puis un titre, un texte ou une image collée suit son mouvement.

Comment faire
1. Panneau IA, section « Sujet à suivre » : « 1. Dessiner le sujet dans le lecteur », puis tracez un rectangle sur le lecteur.
2. « 2. Suivre le sujet » (moteur TrackerVit embarqué, avec CSRT en secours).
3. Sélectionnez le titre ou le clip à faire suivre, placez-le à côté du sujet, puis « 3. Faire suivre l’élément sélectionné ».
4. Ctrl+Z annule en une seule étape.

Limites connues
- Un seul sujet à la fois.
- Si le sujet sort de l'image ou est masqué, le suivi s'arrête et l'élément garde sa dernière position.
- Position uniquement (pas d'échelle ni de rotation).
- Un nouveau suivi remplace les keyframes de position de l'élément.

Technique
- Keyframes de position simplifiées (≤ 80), expressions FFmpeg équilibrées (plus d'erreur « Missing ')' » sur de longs suivis).
- Flou de visage : rayon limité pour les très petits visages (FFmpeg 8.1.x).
- Modèle : resources/models/object_tracking_vittrack_2023sep.onnx (licence incluse).
