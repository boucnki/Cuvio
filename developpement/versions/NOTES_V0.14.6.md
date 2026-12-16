# CutDeck V0.14.6 — Retours du test de la V0.14

**Son qui disparaît quand on change de sortie audio** (enceintes ↔ casque) : corrigé. CutDeck suit maintenant la sortie choisie dans Windows ; la lecture reprend sur la nouvelle sortie, sans redémarrer.

**Outils IA** : l'Assistant est retiré. L'onglet IA montre les outils en tuiles, deux par ligne. Un clic ouvre la page de l'outil (le panneau s'élargit si ses réglages n'y tiennent pas), « ← Outils IA » pour revenir.

**Mode Simple retiré** pour l'instant : tout est visible, la timeline se redimensionne de nouveau normalement.

**Style de texte au clic droit** : sur un titre (dans le lecteur ou sur la timeline), « Style de texte » propose les récents, les favoris et tous les styles par catégorie.

**Menus rangés** : nouveau menu Édition (annuler, couper, copier, coller, supprimer), menu Montage plus court avec des sous-menus Lecture et navigation, Espace de travail, Marqueurs (et Chapitres YouTube).

**Plusieurs séquences par projet**, comme Premiere
- Onglets au-dessus de la timeline : clic pour changer, double-clic pour renommer, clic droit pour dupliquer ou supprimer, « + » pour en ajouter.
- Menu Séquence : nouvelle (Ctrl+Alt+N), dupliquer, renommer, supprimer, suivante / précédente (Ctrl+PgSuiv / Ctrl+PgPréc), fréquence d'image.
- Chaque séquence a son format, sa fréquence, sa timeline, ses sous-titres et ses marqueurs ; les médias sont communs.
- **Fichier › Importer un projet…** (Ctrl+Alt+I) : les séquences et les médias d'un autre projet rejoignent celui-ci. Ouvrir un projet remplace toujours le projet ouvert.

**Nouveau projet direct** : plus d'écran « Commencer ». Le **premier clip vidéo posé** sur une séquence neuve fixe son format (9:16, 16:9…) et sa fréquence. Si tu choisis le format toi-même (ou un modèle), il est gardé. Les projets récents sont dans Fichier › Projets récents.

---

## À tester

1. Lancer une vidéo, changer de sortie audio dans Windows (casque / enceintes) : le son doit suivre sans relancer CutDeck.
2. Onglet IA : tuiles deux par ligne, ouvrir un outil, « ← Outils IA ».
3. Timeline : agrandir / réduire avec la séparation au-dessus.
4. Clic droit sur un titre (lecteur et timeline) › Style de texte.
5. Nouveau projet → glisser une vidéo verticale sur la timeline : la séquence passe en 9:16 à la bonne fréquence. Ctrl+Z remet tout.
6. Séquences : « + », changer d'onglet, renommer, dupliquer, supprimer, Ctrl+Z ; enregistrer, rouvrir.
7. Fichier › Importer un projet… avec un ancien projet.
8. Les menus Édition, Montage et Séquence.

Envoie le diagnostic complet après le test (menu Diagnostic).
