# CutDeck V0.12.3 — Détourage d'objets (et titre derrière)

**Nouveau : détourer un objet ou une zone, pas seulement une personne.** Par exemple une tasse, une voiture, un animal, un logo ou un bâtiment.
1. Sélectionne le clip et place la tête de lecture sur une image où l'objet est bien visible.
2. Onglet IA › Détourage :
   - **Quoi : Objet ou zone (rectangle à dessiner)** ;
   - choisis le fond (flou, couleur, transparent, ou « Fond d'origine » pour un titre derrière).
3. Clique « Dessiner l'objet puis détourer », puis dessine un rectangle bien ajusté autour de l'objet dans le lecteur (« Annuler » pour renoncer).
4. CutDeck suit le rectangle sur tout le clip et détoure l'objet image par image avec MobileSAM.

**Titre derrière un objet :** coche « Derrière le sujet détouré » dans l'inspecteur du titre, comme pour une personne.

Bon à savoir :
- Un clip a un seul détourage à la fois : la personne OU un objet.
- Pour changer d'objet : « Retirer le détourage », puis redessine.
- C'est plus lent que pour une personne, surtout sans carte graphique.
- Sur le processeur, une image sur deux reprend le masque précédent, décalé comme le rectangle.
- Si ce n'est pas encore fait, relance INSTALLER_CUTDECK.bat une fois : il ajoute le calcul sur la carte graphique.

669 tests réussis, banc de parité 66/66.
