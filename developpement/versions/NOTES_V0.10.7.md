# CutDeck V0.10.7 — Calques (1) : fusion et incrustation

Nouvel onglet **Calque** dans l'inspecteur, après Transitions. Si l'onglet est caché derrière les flèches, le bouton « ⧉ Calque » en haut de l'onglet Effets y mène.

**Modes de fusion.** Chaque clip peut se mélanger avec les pistes du dessous au lieu de les recouvrir. 14 modes sont disponibles :
- Normal ;
- Produit : le blanc disparaît, pour les ombres et les textures ;
- Écran et Ajout : le noir disparaît, pour les flammes, la fumée et les lumières ;
- Incrustation, Lumière tamisée, Lumière crue ;
- Obscurcir, Éclaircir ;
- Densité couleur − et Densité couleur + ;
- Différence, Exclusion, Soustraction.

L'opacité et les fondus du clip dosent le mélange. Un clip fusionné porte une pastille violette dans la timeline, par exemple « ⧉ Écran ».

**Incrustation en un clic.** Sélectionne le clip, puis choisis :
- **Image dans l'image** : un des 4 coins, à un tiers de la taille, avec une marge, des coins arrondis et une fine bordure blanche. Le clip doit être sur une piste au-dessus (V2, V3…).
- **Moitié gauche, droite, haut ou bas** : le clip est recadré pour remplir exactement sa moitié, sans bande noire.
- **Côte à côte** ou **Haut / bas** : sélectionne 2 clips sur 2 pistes. Le clip de la piste du dessous va à gauche ou en haut.
- **Plein cadre** : remet le clip comme avant.

**Bordure et coins arrondis.** Ils se règlent sur n'importe quel clip :
- coins de 0 à 100 % ;
- bordure de 0 à 20 % du plus petit côté du clip ;
- couleur au choix.

Chaque réglage s'annule avec un seul Ctrl+Z, et le lecteur et l'export donnent la même image (vérifié).

**Correctif :** couper un clip (lame, coupe aux changements de scène ou aux silences) faisait perdre ses effets au morceau de droite. Les effets et les réglages de calque sont maintenant gardés sur chaque morceau.

À venir dans les calques : masques (formes, bord adouci), fond vert et vidéos transparentes.
