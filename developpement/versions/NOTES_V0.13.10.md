# CutDeck V0.13.10 — Sans virgules ni points, lignes visibles

Petite version avant la clôture de la V0.13.

**Sous-titres sans virgules ni points**
- Nouvelle case « Sans virgules ni points » en haut de la fenêtre Sous-titres (à côté de « Incruster dans la vidéo »).
- Elle masque les virgules, points, points-virgules, deux-points et « … » dans la vidéo : lecteur et export identiques. « ? » et « ! » restent (ils portent le ton). « 3,5 » ou « site.com » ne changent pas.
- Ton texte, tes mots chronométrés et le fichier SRT gardent leur ponctuation : décoche la case et tout revient. Un seul réglage pour tous les sous-titres, annulable avec Ctrl+Z.

**Lignes visibles dans l'onglet Texte**
- Sous le texte du sous-titre choisi, un aperçu montre les mots en pastilles, ligne par ligne, comme dans la vidéo (y compris les lignes coupées automatiquement par CutDeck). Les pastilles suivent la case « sans virgules ni points ».
- Clique un mot (contour jaune) : « ↓ Mot à la ligne du dessous » ou « ↑ Mot à la ligne du dessus », ou Entrée / Suppr dans l'aperçu, ← → pour le mot voisin. Le résultat se voit tout de suite.
- Le déplacement suit les lignes affichées : avant, seuls les retours à la ligne écrits à la main comptaient. Un mot en bout de ligne descend en tête de la ligne du dessous ; un mot au milieu descend avec la fin de sa ligne ; et à l'inverse vers le haut. Dans le lecteur, Entrée / Suppr se comportent pareil.

**Interface plus fluide**
- Ton dernier diagnostic montre une lecture régulière (29 images/s en médiane, démarrage du son en 78 ms en médiane). Il y reste quelques blocages de ~0,45 s : l'un venait du nettoyage du cache des sous-titres, qui parcourait le disque pendant que l'interface attendait. Il se fait maintenant sans la bloquer.

Tous les tests réussissent ; banc de parité lecteur/export conforme.
