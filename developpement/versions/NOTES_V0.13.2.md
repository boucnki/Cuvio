# CutDeck V0.13.2 — Longs montages : la lecture démarre

Correctif. Contient aussi la V0.13.0 (sous-titres dans plusieurs langues) et la V0.13.1 (montage par le texte), que tu n'as pas encore testées.

**« Chargement de la lecture… » sans fin** : avec ton vlog (79 rushes 4K, 30 minutes), CutDeck ouvrait les 79 fichiers d'un coup dans le moteur de lecture, chacun avec un décodeur de la carte graphique. Aucune image n'arrivait, même après 40 s.
- La lecture est maintenant découpée en **fenêtres de 4 rushes au plus** (8 pour le son). La fenêtre suivante est préparée 4 s avant la fin de la précédente, puis prend le relais **à l'image et à l'échantillon près** : pas de saut, pas de décalage du son. Les fenêtres changent au début d'un clip, jamais pendant une transition.
- Un petit montage reste lu comme avant (une seule fenêtre).
- **Sécurité** : si aucune image n'arrive en 25 s, CutDeck arrête et essaie la voie suivante (carte → décodage simple → processeur), au lieu de rester bloqué.

**Vidéos de téléphone tenues droites** : la carte graphique ne savait pas les tourner. Elles passaient donc par la voie lente, et CutDeck préparait un proxy pour **chaque** rush (30 à 50 s chacun, plus de 40 minutes pour ton vlog). Maintenant la carte les lit et les réduit, puis l'image est tournée une fois petite. Plus de proxy à préparer pour ces vidéos.

**Explorateur de médias : plusieurs médias d'un coup**
- **Ctrl + clic**, **Maj + clic**, **Ctrl+A** ou un cadre tracé à la souris pour en choisir plusieurs ;
- **« Ajouter les N médias au montage »** : ils se placent à la suite, dans l'ordre de la liste ;
- ou **glisse la sélection** dans la timeline : ils sont posés à la suite à l'endroit du dépôt ;
- **un seul Ctrl+Z** annule l'ajout.

Mesures sur le PC de test (80 rushes, 5 min 20, sans carte graphique) : première image en 0,16 s au lieu de 1,8 s ; 20 fenêtres ; 9 600 images sur 9 600, toutes dans l'ordre ; son identique, octet pour octet, à une lecture d'un seul tenant. Chez toi, avec 79 décodeurs 4K, la première image n'arrivait jamais.

743 tests réussis ; banc de parité lecteur/export : 67 scènes sur 67 conformes.
