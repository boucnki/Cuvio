# CutDeck V0.11.0 — Lecture régulière

Première livraison de la V0.11 Fluidité.

**Le problème, mesuré dans tes diagnostics.** Pendant la lecture, le décodeur avait jusqu'à 192 images d'avance, et pourtant le lecteur n'en montrait que 21 à 28 par seconde sur une séquence à 30 i/s. Il y avait un à-coup toutes les 0,3 à 0,5 s : une image restait 66 ms à l'écran, puis la suivante était sautée.

**La cause.**
- Le moment d'afficher l'image suivante était réglé par sa propre minuterie, alors que le choix de l'image dépendait de l'horloge du son.
- Sous Windows, la minuterie normale tombe par paliers de 15,6 ms, et l'horloge du son se recalait par petits arrêts.
- Ces deux décalages faisaient tomber l'image tantôt « pas encore prête » (attente d'une image entière), tantôt « en retard » (sautée).

**Ce qui change.**
- Le lecteur se réveille au moment exact où l'image devient due d'après l'horloge. S'il se réveille un peu tôt, il attend le temps qui reste au lieu d'attendre une image entière.
- Une image n'est sautée que si la suivante a déjà plus d'un quart d'image de retard. Un retard de minuterie de 15 ms ne fait plus perdre d'image.
- L'horloge se recale sur le son en douceur (vitesse ±12 %), sans s'arrêter ni sauter.
- Pendant la lecture, CutDeck demande à Windows une minuterie à 1 ms, comme les lecteurs vidéo. Le réglage normal revient à la pause.

**Mesures** (banc de cadence `developpement/dev/banc_cadence.py`, qui rejoue la boucle du lecteur avec la minuterie Windows) :

| 30 i/s, sur 30 s | Avant | Après | Après, si Windows refuse la minuterie 1 ms |
|---|---|---|---|
| Images sautées | 14,7 | 0 | 0,3 |
| À-coups par minute | 87 | 15 | 49 |

Les à-coups qui restent viennent des moments où l'interface est occupée (clic, frise redessinée).

Avec la minuterie à 1 ms, l'écart moyen entre le son et l'image est de 3,6 ms.

Lecture réelle (Linux, sans fenêtre, 9 s) : avant, 10 ratés et 2 images sautées ; après, 0 raté, 0 saut, 0 à-coup.

**Diagnostic.** La section « Fluidité » de LISEZ-MOI indique maintenant pour chaque lecture le nombre d'à-coups (par minute), les images par seconde réelles, le retard moyen et si la minuterie à 1 ms est active.

À venir dans la V0.11 : tête de lecture et démarrage plus rapides, 4K sans proxy, export.
