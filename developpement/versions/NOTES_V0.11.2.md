# CutDeck V0.11.2 — Rendu d'aperçu et 4K

Troisième livraison de la V0.11 Fluidité. Elle contient aussi la V0.11.0 (lecture régulière) et la V0.11.1 (tête de lecture), pas encore testées : voir `developpement/versions/`.

## Rendu d'aperçu automatique
Quand le lecteur est à l'arrêt, CutDeck calcule en arrière-plan le montage tel que le lecteur le montre, par morceaux de 2 s : 60 s après la tête de lecture, 10 s avant. À la lecture, les morceaux prêts sont simplement relus : effets, fond vert, calques et originaux 4K ne sont plus calculés pendant la lecture.
- Le démarrage de la lecture est presque immédiat.
- La cadence ne dépend plus de la lourdeur du montage.
- Une modification ne fait recalculer que les morceaux qu'elle touche ; le reste est réutilisé.
- Les titres et sous-titres ne sont pas dans ces morceaux : ils restent dessinés en direct, toujours nets.
- Le rendu attend la fin des proxys, s'arrête dès que tu lis, cliques ou modifies, et tourne en priorité basse.
- La barre d'état indique « Rendu d’aperçu : x s prêtes ».
- Le cache est dans `%LOCALAPPDATA%\CutDeck\RenderCache`, plafonné à 3 Go : les morceaux les plus anciens partent.

## Originaux 4K sans proxy
- **Carte NVIDIA** : un original 4K (H.264, HEVC, VP9…) est décodé ET réduit par la carte avant d'arriver au processeur, comme un proxy fait à la volée. CutDeck vérifie d'abord, en arrière-plan, que la carte répond.
  - Ne sont pas concernés : vidéos de téléphone tournées, HDR, transparentes, stabilisées, recadrées ou floutées.
  - Au premier échec, la voie habituelle reprend pour le reste de la session.
- **Processeur** : un original 4K était décodé avec 2 fils seulement. Il en a maintenant jusqu'à 6 (4 sur ton PC), et le graphe d'effets 4 au lieu de 2.

## Mesures
Lecture de 9 s, montage à 2 pistes : fond 4K avec flou et grain, et vidéo en mode Écran par-dessus. Mesuré sur un processeur de 2 fils.

| | Lecture directe | Depuis le rendu d'aperçu |
|---|---|---|
| Première image | 323 ms | 54 ms |
| Images préparées par seconde | 32 | 68 |
| Ratés d'affichage | 41 | 0 |

- Passage du rendu à la lecture directe (fin de la zone rendue) : aucun trou, aucune image en double.
- Rendu : environ 1 s de calcul par morceau de 2 s, en arrière-plan.
- Images du rendu comparées à la lecture directe : écart moyen inférieur à 1,5 niveau sur 255.

## Vérifications
- 612 tests réussis.
- Banc de parité : 61/61.

Je n'ai pas pu tester la voie NVIDIA ici (pas de carte). Le graphe a été vérifié avec un équivalent processeur, et ton diagnostic dira si la carte a été utilisée (`gpu_scale`).

## Diagnostic
La section « Fluidité » indique les morceaux rendus (durée, taille), les images lues depuis le rendu, et pour chaque lecture le nombre d'images « depuis le rendu ».
