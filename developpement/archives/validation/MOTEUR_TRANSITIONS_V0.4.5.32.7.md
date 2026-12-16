# CutDeck V0.4.5.32.7 — moteur de transitions

## Pipeline live

1. L'ajout ou la modification d'une transition programme son rendu en arrière-plan.
2. Lecture/pause/seek ne peuvent ni annuler ni relancer ce travail.
3. Le lecteur utilise uniquement les carriers RGBA/NUT déjà terminés au démarrage de la session.
4. Une transition encore absente reste une coupe franche jusqu'à la prochaine lecture ; elle n'est jamais injectée au milieu du flux.
5. FFmpeg consomme le carrier dans le même graphe que les clips et l'image en pause.
6. Le présentateur Qt reste séquentiel et le paint-ack confirme N avant N+1.

## Correctif interface V32.7

- la sélection d'une transition bloque temporairement les signaux de scène ;
- une reconstruction de timeline ignore les callbacks de sélection ;
- le panneau d'inspection ne redésélectionne plus les clips après réception de
  `transitionSelected` ;
- amorçage : 2 frames vidéo et 100 ms d'audio.

## Frontières temporelles

Les côtés A/B utilisent un intervalle source continu autour de la coupe. Après
quantification CFR `round=down`, une frame technique est ajoutée avant le trim
demi-ouvert ; l'overlay peut ainsi consommer la vraie dernière frame sans écran
noir, puis son `enable` l'empêche de fuir hors du clip.

## Cache et concurrence

- carrier content-addressed, schéma 10 ;
- anciens caches H.264/YUV420 invalidés ;
- préparation asynchrone indépendante des sessions ;
- single-flight par transition ;
- cache preview borné ;
- ABI 8 natif ;
- D3D11/WARP/CPU avec fallback explicite ;
- packages isolés en cas d'échec.
