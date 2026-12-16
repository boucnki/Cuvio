# CutDeck V0.10.7.1 — Correctifs des calques

**Vidéos verticales de téléphone remises droites.** Une vidéo filmée téléphone tenu droit est enregistrée « couchée », avec une consigne de rotation. CutDeck lit maintenant cette consigne : la vidéo apparaît debout et sa taille est juste (2160 × 3840).
- Les projets déjà enregistrés sont corrigés tout seuls à l'ouverture.
- La préparation de la lecture fluide de ces vidéos est refaite une fois.
- La préparation 100 % carte graphique ne savait pas tourner l'image. Ces vidéos passent donc par la voie « décodage NVIDIA » : à peine plus lente, et l'image est droite.

**Boutons d'outils dans le coin de la timeline**, au-dessus des pistes :
- **⧉** ouvre l'onglet Calque ;
- **T** active l'outil Texte, comme la touche T.

**Son de l'incrustation.** Nouveau réglage « Son » dans l'onglet Calque, pour un clip posé au-dessus d'un autre :
- **Les deux sons** : par exemple le jeu et ta caméra. C'est le réglage mis par défaut par les boutons d'incrustation.
- **Seulement ce clip** : comme avant, le son du dessous est coupé pendant ce clip.
- **Seulement le clip du dessous** : ce clip devient muet.

**Bordure « Aucune »** : un clic retire la bordure.
