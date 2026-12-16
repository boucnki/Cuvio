# CutDeck V0.13.0 — Sous-titres dans plusieurs langues

Première livraison de la V0.13 (Voix et parole) : les langues.

**Transcription dans ta langue** (fenêtre Sous-titres) :
- **Langue parlée** : Français, Anglais, Espagnol, Portugais, Allemand, Italien, Néerlandais, puis une vingtaine d'autres (arabe, turc, russe, japonais, chinois…), ou **Détection automatique** : CutDeck écoute d'abord 30 s, reconnaît la langue, puis transcrit dans cette langue.
- La qualité (Rapide / Précision maximale) se choisit à part.
- L'astuce qui donnait une ponctuation propre en français marche maintenant aussi pour les 6 autres langues principales.
- Japonais et chinois : plus d'espaces parasites entre les mots.

**Traduction des sous-titres, hors ligne** : bouton **« Traduire en… »**. Exemple : tu parles français, tu coches Anglais → une piste de sous-titres anglais apparaît, aux mêmes temps.
- Traduction **par phrases entières** (recommandé : les sous-titres d'une même phrase sont traduits ensemble, puis le texte est réparti sur leurs temps) ou sous-titre par sous-titre.
- Les mots traduits ont leurs propres temps : les effets mot à mot marchent sur la traduction.
- Plusieurs langues d'un coup (Anglais + Espagnol…).
- Moteur : modèles de **Firefox Translations** (Mozilla, licence libre MPL-2.0, utilisables même pour un logiciel payant), qui tournent sur le processeur. Chaque paire de langues pèse 20 à 40 Mo et n'est téléchargée qu'une fois ; l'installateur prépare déjà français ↔ anglais. Sans modèle direct (ex. français → espagnol), la traduction passe par l'anglais.
- Une traduction reste modifiable à la main, comme les sous-titres d'origine.

**Une piste par langue** : le menu à côté de « Afficher dans le lecteur… » choisit la langue affichée (et incrustée). Chaque langue garde son texte **et son style**. Boutons « Langue… » (indiquer la langue d'une piste importée en SRT) et « Supprimer la langue ». Les pistes de toutes les langues suivent les coupes du montage.

**Export** : quand le projet a plusieurs langues, choix de la **langue incrustée**, case **« Une vidéo par langue »** (Film_FR.mp4, Film_EN.mp4… ajoutées à la file) et **fichiers de sous-titres de chaque langue** à côté de la vidéo (Film.srt, Film.en.srt…).

À vérifier chez toi : la qualité des traductions (le bac à sable de test n'a pas accès aux modèles), l'arabe (écriture de droite à gauche) et les polices des langues non latines.

722 tests réussis ; banc de parité lecteur/export : 67 scènes sur 67 conformes.
