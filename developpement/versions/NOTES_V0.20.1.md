# CutDeck V0.20.1 — Transitions lumière et mouvement rapide

Demande de Clément : des transitions « lumière » façon CapCut, et des transitions « motion / whip pan » (mouvement brusque de caméra, zoom ou flou directionnel qui donne de l'énergie, très utilisées en vlog, sport et formats courts). But : des transitions professionnelles et créatives.

Il y a maintenant **94 transitions** (77 en V0.20.0). Elles se posent toujours entre deux plans entiers et donnent la même image dans l'aperçu et à l'export.

## Lumière (nouvelle famille)
- **Fuites de lumière** : chaude (orange), froide (bleue), arc-en-ciel, brûlure de pellicule. Une lumière traverse l'image et culmine au moment du passage ; dessous, les deux plans se fondent.
- **Flashs et éclats** :
  - flash blanc ;
  - double flash (deux éclairs façon appareil photo) ;
  - éclat lumineux (l'image rayonne avant de passer) ;
  - surexposition (l'image « brûle » au blanc puis revient) ;
  - balayage lumineux (une bande de lumière en diagonale) ;
  - reflet d'objectif (point lumineux, traînée et halo).

## Mouvement rapide (nouvelle famille)
- **Whip pan** dans les 4 directions : l'image file d'un coup comme un mouvement brusque de caméra. Le mouvement accélère puis freine, avec un flou de mouvement dans la direction du geste.
- **Zoom punch** : on fonce dans l'image A, coupe au plus fort, puis B arrive zoomé et se pose, avec un flou au moment du choc.
- **Zoom rotatif** et **tourbillon flou** : la même chose avec une rotation. L'image est assez agrandie pour ne jamais montrer de coins noirs.
- **Secousse** : la caméra tremble sur la coupe.

## Correctif (V0.20.0)
- Pour plusieurs transitions qui coupent au milieu (flash, glitch…), le plan B arrivait avec un retard égal à la moitié de la transition. Corrigé : B est toujours à son instant réel.
- La dernière image d'une transition est maintenant exactement B. Avant, il restait un léger décalage (glissements, zooms) qui sautait à la fin.

## Vérifié
- Chaque transition, nouvelles comprises, est posée entre deux plans entiers. L'image du lecteur est comparée à celle de l'export à 30, 50 et 70 %.
- Un test vérifie qu'à la fin de chaque transition on voit B à son instant réel.
