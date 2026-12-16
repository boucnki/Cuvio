# CutDeck V0.19.5 — Multicam optimisé, clôture de la V0.19

Demande de Clément après la V0.19.4 : une dernière version d'optimisation pour conclure le multicam. Le « faux multicam » à une caméra passe après la V1.0.

Tout vient du diagnostic de l'essai à 8 caméras (V0.19.3).

## Plus de gel au premier ▶
- Windows annonce souvent un « changement de sortie audio » (11 fois pendant l'essai). CutDeck relisait alors la sortie au Lecture suivant, dans l'interface : **gel de 10,9 s** au moment d'appuyer sur ▶ (c'était aussi le « gel de 5,5 s au premier ▶ » noté depuis la V0.18).
- La sortie est maintenant relue tout de suite, dans un fil, sans bloquer ; ▶ part avec la sortie déjà prête. Une rafale d'annonces ne relit qu'une fois de plus.

## Lecture d'une séquence multicam
- **Proxys complets pour les caméras multicam** : avant, chaque changement d'angle (touches 1-9, montage automatique, « Autre version ») changeait les passages utilisés et faisait refaire les proxys partiels des 8 caméras, en concurrence avec la lecture.
- **Vue des angles** : en lecture, vignettes toutes les 1,2 s (au lieu de 0,25 s), 2 à la fois, à basse priorité ; plus aucune lecture d'image quand la fenêtre est fermée (avant, elle continuait à lancer 8 lectures toutes les 0,25 s en arrière-plan).
- **Forme d'onde** du son principal (un plan de 3 à 4 min) : crêtes calculées une fois au lieu d'à chaque image de la lecture (0,65 s de gel mesuré).

## Montage automatique
- Calcul du montage environ 8 fois plus rapide (sommes cumulées des courbes de chaque caméra) : « Autre version » ou un changement de rythme ne figent plus l'interface à 8 caméras (0,5 s de gel mesuré avant).

## Bilan de la V0.19 multicam
Synchro par le son (V0.19.0), .aif (V0.19.0.1), montage automatique posé / normal / dynamique, musique ou parole (V0.19.1), logique de montage par rôles (V0.19.2), son principal au choix et montage qui suit ce qui se passe dans chaque caméra, prêt pour 8 caméras (V0.19.3), silence retiré (V0.19.4), optimisation (V0.19.5).

Reste noté pour plus tard : « faux multicam » à une seule caméra (recadrage sur la personne qui parle), « qui parle » par empreintes de voix quand les micros des caméras ne suffisent pas, rires.
