# CutDeck V0.12.4 — Retours sur le détourage, l'export et les titres

**Export bien plus rapide quand un clip est zoomé** (ton clip 4K à 316 % dans une séquence verticale) :
- seule la partie visible du clip est agrandie (avant : toute l'image, 6 800 px de large, à chaque image) ;
- la copie de la personne utilisée pour un « texte derrière » n'est calculée que pendant ce texte (avant : sur tout le clip).
- Mesuré sur une copie de ton projet (19,6 s, 2160 × 3840) : 2,2 fois moins de calcul.
- **Le temps restant s'affiche pendant l'export** (fenêtre Exports et barre du bas).
- Corrigé : dans un export plus petit que le projet (par ex. Discord 720p d'un projet 4K), un clip déplacé partait trop loin.

**Texte derrière le sujet, plus facile à trouver :**
- la case est maintenant **en haut du panneau du titre**, encadrée ;
- **clic droit sur un titre dans la timeline › « Passer derrière le sujet détouré »** ;
- dans IA › Détourage, un bouton **« Ajouter un texte derrière le sujet »** crée le titre déjà placé derrière.

**Titres :**
- **Word Bounce réparé** : les mots étaient découpés au hasard (lettres coupées) et le rebond se voyait à peine. Maintenant les mots sont découpés là où l'encre s'arrête, et ils tombent bien en place.
- **Nouvel effet d'entrée « Lettre par lettre »** : chaque lettre apparaît à son tour (petit fondu), avec le réglage **« Entre chaque lettre »** en secondes. La durée s'adapte toute seule au nombre de lettres.

**Export :** le choix actif (« Tout le montage », « Espace de travail »…) est surligné en bleu au lieu d'un petit point.

**Détourage d'un objet (l'haltère) :** MobileSAM propose 4 découpes à chaque image ; CutDeck garde maintenant celle qui prolonge l'image précédente. L'objet ne saute plus sur le bras ou la manche, et s'il est un instant introuvable, le masque précédent est gardé au lieu de montrer toute l'image. Sur une scène test (objet tenu par un bras), le masque reste juste à 99 % sur toutes les images (avant : perdu au bout d'une seconde).

**Suivi de sujet plus précis :** nouveau choix **« Quoi suivre »** dans IA › Suivi de sujet :
- *Automatique* (personne si un visage est dans le rectangle, sinon objet) ;
- *Une personne entière* (suivie grâce à son visage) ;
- *Un objet ou une partie du corps (précis)* : main, tête, ballon… L'IA de détourage recale régulièrement le rectangle sur l'objet, le rectangle ne grossit plus jusqu'à toute la personne. Plus lent (surtout sans carte graphique).
- Sur une scène test (main qui bouge devant le corps) : écart moyen du centre 23 px au lieu de 104 px.

685 tests réussis.
