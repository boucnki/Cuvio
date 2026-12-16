# CutDeck V0.8.3.1 — Suivi de sujet fiable + cadrage sur le sujet

Retour de test V0.8.3 : le suivi s'arrêtait au bout de 2,3 s, était lent sur une vidéo 4K, et la vidéo ne zoomait pas sur le sujet.

Nouveau : cadrer la vidéo sur le sujet
- Après « 2. Suivre le sujet », choisissez un zoom (×1,25, ×1,5, ×2 ou sans zoom) puis « 3. Cadrer la vidéo sur le sujet ».
- La vidéo zoome et se déplace pour garder le sujet au centre, sans bord noir. Pour une personne, son visage est placé un peu au-dessus du centre.
- Fonctionne aussi dans un projet 9:16 avec une vidéo 16:9 (« Sans zoom » suffit alors pour suivre la personne).
- Ctrl+Z annule en une étape. Faire suivre un texte ou une image reste possible.

Suivi plus fiable
- Le suivi ne s'arrête plus sur une baisse de confiance du suiveur : sur vos vidéos, ce score ne disait pas quand il se trompait.
- Si le rectangle contient un visage, le sujet est suivi grâce à ce visage, reconnu sur tout le clip (même analyse que le flou et le 9:16). Sur votre vidéo : suivi sur les 11 s ; sur la vidéo à deux personnes : la bonne personne pendant 39 s.
- Un objet (lampe, etc.) est suivi par l'image ; le suivi s'arrête s'il sort du cadre ou devient méconnaissable.

Plus rapide
- Les analyses (visages, suivi) lisent le proxy d'aperçu déjà créé, ou utilisent le décodage matériel pour les vidéos 4K HEVC de téléphone : environ 2 fois plus rapide.
- Export d'une vidéo cadrée : la partie visible est découpée avant l'agrandissement, environ 2 fois plus rapide en 4K.

Limites
- Un seul sujet à la fois. Cadrer remplace le zoom et la position animés du clip.
- Si le sujet est collé au bord de l'image, il ne peut pas être centré sans bord noir : augmentez le zoom.
