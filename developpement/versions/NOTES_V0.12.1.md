# CutDeck V0.12.1 — Détourage plus précis et plus rapide

**Relance INSTALLER_CUTDECK.bat une fois.** Il ajoute le moteur qui fait tourner le détourage sur la carte graphique (25 Mo à télécharger).

**Nouveau modèle de détourage : MODNet.**
- Il détoure les personnes beaucoup plus finement : cheveux, épaules, bords.
- Il ne garde plus des morceaux du décor, et les petites taches isolées sont retirées.
- Il tourne sur la carte graphique quand c'est possible, quelle que soit la marque (NVIDIA, AMD, Intel). Sinon il tourne sur le processeur.

**Plus rapide.**
- Une vidéo 4K de téléphone est maintenant lue et réduite par la carte graphique pendant l'analyse. Avant, le processeur réduisait chaque image 4K, ce qui ralentissait ton essai à environ 12 images/s.
- La lecture de la vidéo, le réseau et l'écriture des masques travaillent en même temps.
- Le temps restant s'affiche pendant l'analyse.
- Une fois l'analyse finie, le message dit si elle a tourné sur la carte graphique ou sur le processeur.

**Précision au choix**, dans la section Détourage :
- **Haute** (par défaut) : MODNet ;
- **Rapide** : l'ancien modèle léger, utile sans carte graphique pour un long clip.

Les clips déjà détourés en V0.12.0 gardent leur détourage. Pour passer au nouveau modèle sur un clip déjà détouré :
1. Clique « Retirer le détourage ».
2. Clique « Détourer la personne ».

655 tests réussis, banc de parité 64/64.
