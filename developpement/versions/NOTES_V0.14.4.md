# CutDeck V0.14.4 — Modèles, Mes styles, chapitres (avec la V0.14.3 : médias manquants)

Quatrième et cinquième livraisons de la V0.14 « Simplicité », réunies dans ce ZIP.

## V0.14.4

**Modèles de projet** (Fichier › Nouveau projet : …, ou Ctrl+K)
- **Vlog YouTube** : 1080p à 30 i/s, sous-titres sobres en bas.
- **Short 9:16** : vertical 1080×1920 à 30 i/s, sous-titres gros, mot prononcé surligné, 3 mots, au centre.
- **Podcast** : 16:9 à 25 i/s, sous-titres lisibles sur deux lignes.

**Mes styles** (Montage › Mes styles…, Ctrl+Alt+S)
- Enregistre l'habillage du projet : piste de sous-titres (style, position, mots par ligne, animations), style d'un titre (celui sélectionné, sinon le premier), effets d'un clip (celui sélectionné, sinon le premier qui en a), voix propre.
- Applique un style enregistré à un autre projet, en un seul Ctrl+Z : sous-titres, tous les titres, effets des clips vidéo, voix propre des clips sonores. Verrou, visibilité et incrustation de la piste ne changent pas.

**Marqueurs et chapitres YouTube**
- **M** pose un marqueur à la tête de lecture (drapeau dans la règle). Double-clic sur le marqueur, ou Montage › Nommer le marqueur à la tête…, pour lui donner un nom. Ctrl+Haut / Ctrl+Bas : marqueur précédent / suivant. Clic droit dans la timeline : ajouter, nommer, supprimer.
- **Fichier › Chapitres YouTube…** : le texte « 00:00 Intro / 01:23 Le sujet… » à coller dans la description, avec un bouton Copier. CutDeck ajoute « Intro » à 00:00 s'il manque et prévient si un chapitre fait moins de 10 s ou s'il y en a moins de 3 (règles YouTube).
- Les marqueurs sont enregistrés dans le projet et ne relancent aucun rendu.

## V0.14.3 — Médias manquants

- **Retrouver d'un coup** : bandeau « ⚠ N média(s) manquant(s) — Retrouver… » dans Médias, Fichier › Retrouver les médias manquants…, ou clic droit sur un média MANQUANT. Tu choisis le dossier : CutDeck retrouve les fichiers par leur nom (sous-dossiers compris) et vérifie leur **empreinte** (taille + premier et dernier Mo) ; un homonyme différent est ignoré et signalé. Retrouver un fichier à la main relie aussi ses voisins. Un seul Ctrl+Z.
- **Mire hors ligne** : un clip dont le fichier manque s'affiche « MÉDIA HORS LIGNE » avec le nom du fichier au lieu de bloquer la lecture. L'export refuse toujours de partir tant qu'un média utilisé manque.
- **Rassembler le projet** (Fichier) : copie tous les médias dans « <projet>_medias » à côté du projet, fait pointer le projet dessus et l'enregistre.

Suite : V0.14.5 (tutoriel, écran vide utile, clôture de la V0.14).
