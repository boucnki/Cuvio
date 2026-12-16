# CutDeck V0.12.6 — Export et moteur nettement plus rapides

Mesures faites sur des copies de tes cas (vidéo 4K, ordinateur de test à 2 cœurs, sans carte graphique). Sur ton PC, les gains devraient être au moins aussi grands.

**Zoom animé (recettes « Battements », « Zoom progressif », « Zoom rebond », « Dézoom »…)** : le zoom est maintenant calculé uniquement sur la partie de l'image qui sera vue, en vidéo normale, au lieu d'une grande toile transparente zoomée puis superposée. **3,5 fois plus rapide** (15 s → 4,5 s de calcul pour 4 s de vidéo 4K verticale). Image identique à moins d'un pixel près. (Un zoom dont la position bouge aussi garde l'ancienne méthode.)

**Effets** (le lecteur en profite aussi) :
- **Vignette** : le masque est calculé une seule fois au lieu de l'être à chaque image : 4 à 12 fois plus rapide.
- **Flou et halo** : le grand flou est calculé sur une image réduite au quart puis agrandi (même résultat à 1 niveau près) : 2 à 2,5 fois plus rapide en 1080p et en 4K.
- **Effets animés des recettes** (glitch, décalage RVB, flash…) : en dehors des moments où l'effet est visible, il n'est plus calculé du tout (avant : calculé sur tout le clip, puis mélangé à 0 %).
- Exemple : sépia + vignette + flou + halo : 21,8 s → 11 s.

**Détourage** : il est calculé à la taille où le clip sera vu. Un clip 4K détouré, exporté en 720p (Discord) : 19 s → 9,8 s.

**Export en morceaux parallèles** (file d'exports) : sur un processeur d'au moins 6 fils (ton PC en a 8), la vidéo est découpée en 2 morceaux calculés en même temps, le son est calculé une fois sur tout le montage, puis tout est recollé sans réencodage. Les coupures ne tombent jamais dans un titre, un sous-titre incrusté, un fondu ou une transition (un montage avec transitions s'exporte comme avant). Si quelque chose échoue, l'export repart automatiquement en un seul morceau.

**Ton projet 4K vertical** (clip zoomé à 316 % + zoom progressif + texte derrière la personne) : **97 s → 66 s** en un morceau, **51 s** en deux morceaux.

708 tests réussis ; banc de parité lecteur/export : 67 scènes sur 67 conformes.
