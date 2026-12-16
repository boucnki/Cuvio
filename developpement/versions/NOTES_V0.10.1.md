# CutDeck V0.10.1 — Zooms et effets Punch

**Effets combinés** (inspecteur → onglet *Effets*)

Les réglages sont maintenant communs, puis un bouton par effet :
- intensité (léger, normal, fort) ;
- durée : « Durée auto » donne la durée conseillée de chaque effet ;
- son.

Survoler un bouton affiche sa description. ♪ signale les effets qui ont un bruitage.

*Punch*
- **Moment de vérité** : plan serré, noir et blanc et vignette, puis dézoom lent. Boom.
- **Punch-in** : zoom avant éclair pour souligner une phrase, puis relâché. Whoosh.
- **Impact** : flash blanc, secousse et coup de zoom qui retombent aussitôt. Choc.
- **Dun dun DUN** : trois coups de zoom de plus en plus serrés sur trois notes dramatiques, avec des bords qui s'assombrissent.
- **Photo souvenir** : déclic et flash, puis l'image se fige en photo papier penchée avant que la vidéo reprenne. Insère un arrêt sur image de la durée choisie.

*Zooms*
- **Zoom progressif** : rapprochement lent ; le plan reste ensuite serré.
- **Zoom brutal** : saut instantané en plan serré, puis retour net.
- **Dézoom révélation** : part serré et recule pour révéler la scène.
- **Battement** : petite pulsation, idéale sur un temps fort de musique.
- **Zoom rebond** : zoom élastique qui dépasse sa cible puis se pose.
- **Zoom sur un détail** : zoom avant doux, pause, puis retour au plan d'origine.

Comme avant, tout est créé en vrais points d'animation modifiables, et **un seul Ctrl+Z** annule l'ensemble.

**Timeline** : un clip qui a des effets a maintenant un contour corail et une pastille **fx** (ou **fx 2**, **fx 3**… selon le nombre d'effets actifs).

**Effets revus**
- **Tremblement** : mouvement de caméra à l'épaule au lieu d'une vibration nerveuse. Le curseur est progressif : à 4 % on ne voit presque rien, à 100 % c'est une franche secousse.
- **Halo lumineux**, renommé **Lueur rêveuse** : une intensité partielle assombrissait et floutait l'image, c'est corrigé. Les zones claires débordent maintenant en lueur douce (ambiance rêve ou souvenir).
- **Nouvel effet Cadre photo** : bordure blanche de photo papier.
- Une description s'affiche au survol de chaque effet de la pile.

**Correctif** : un point d'animation en mode « Fixe (saut au point suivant) » prend maintenant sa valeur dès son image. Avant, un saut brusque fait à la main dans ce mode pouvait ne pas apparaître à l'export.
