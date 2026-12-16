# CutDeck V0.14.3 — Médias manquants (livrée avec la V0.14.4)

**Retrouver d'un coup**
- Bandeau « ⚠ N média(s) manquant(s) — Retrouver… » en haut de l'onglet Médias ; Fichier › Retrouver les médias manquants… ; clic droit sur un média MANQUANT › Retrouver ce média…
- Tu choisis le dossier où sont maintenant les fichiers : CutDeck les retrouve par leur nom (sous-dossiers compris) et vérifie leur **empreinte** (taille + premier et dernier Mo) ; un fichier de même nom mais différent est ignoré et signalé. Retrouver un seul fichier à la main relie aussi ses voisins. Un seul Ctrl+Z.
- L'empreinte est calculée à l'import ; les projets d'avant la reçoivent à l'ouverture.

**Mire hors ligne**
- Un clip dont le fichier manque s'affiche dans le lecteur comme une mire « MÉDIA HORS LIGNE » avec le nom du fichier (bandeau « Son hors ligne » pour l'audio) au lieu de bloquer la lecture. L'export refuse toujours de partir tant qu'un média utilisé manque : on ne publie pas une mire par accident.

**Rassembler le projet**
- Fichier › Rassembler le projet… copie tous les médias dans un dossier « <nom du projet>_medias » à côté du projet (barre de progression, arrêt possible), fait pointer le projet dessus et l'enregistre : le dossier se déplace ou se sauvegarde d'un bloc.
