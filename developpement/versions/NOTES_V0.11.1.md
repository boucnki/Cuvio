# CutDeck V0.11.1 — Tête de lecture

Deuxième livraison de la V0.11 Fluidité. Elle contient aussi la V0.11.0 (lecture régulière), que tu n'as pas encore testée : voir `developpement/versions/NOTES_V0.11.0.md`.

**Ce que montraient tes diagnostics.** À l'arrêt, chaque image demandait un calcul FFmpeg complet : 150 à 350 ms, et parfois 1 à 2 s quand le proxy n'était pas prêt. Avancer d'une image, revenir au même endroit ou cliquer sur la frise coûtait ce délai à chaque fois. Pendant qu'on faisait glisser la tête de lecture, l'image ne bougeait pas du tout jusqu'au relâchement.

**Ce qui change.**
- **Images gardées en mémoire** (jusqu'à 96 Mo, environ 180 images). Revenir à une position déjà vue est instantané. Toute modification du montage invalide ces images : une image périmée n'est jamais réaffichée.
- **Images voisines préparées d'avance.** Après chaque image fixe, CutDeck calcule en arrière-plan environ 1 s autour de la tête : 8 images avant, 22 après. Avancer ou reculer image par image (flèches) devient instantané.
  - Ces images sont faites en un seul passage, comme la lecture.
  - Avec un zoom animé, des effets, Densité couleur ± ou un clip recadré ou stabilisé, elles sont calculées une à une (6 images après, 2 avant), exactement comme l'image fixe.
- **L'image suit la tête de lecture pendant le glissement** sur la règle de la frise. L'image en cours de calcul n'est plus annulée à chaque mouvement : elle s'affiche, puis la dernière position demandée suit.
- **Démarrage du son.** Le son démarre maintenant au format natif de ta sortie audio, si elle est stéréo. Tes diagnostics montraient un démarrage en 15 à 80 ms au format natif, contre 140 à 950 ms quand Windows devait convertir. Le diagnostic note maintenant le format natif de la sortie, pour vérifier.

**Correctif trouvé en chemin.** Quand la lecture démarrait au milieu d'un fondu d'ouverture, l'image était décalée d'une image : l'arrondi de FFmpeg tronquait 39,99999 en 39. C'est corrigé ; la lecture d'un fondu est maintenant identique à l'image fixe et à l'export.

**Mesures** (vidéo 4K sans proxy, 3 morceaux) :

| | V0.10 / V0.11.0 | V0.11.1 |
|---|---|---|
| Revenir à une position déjà vue | 190 à 470 ms | 1 ms |
| Avancer d'une image (10 fois) | 380 à 560 ms | 1 ms |
| Images affichées pendant un glissement de 2 s | 0 | 5 à 6 |
| Nouvelle position jamais vue | 150 à 500 ms | inchangé |

**Vérifications.**
- 603 tests réussis.
- Banc de parité : 61/61. Un nouveau contrôle vérifie, pour chaque scène, que l'image préparée d'avance est identique, pixel pour pixel, à l'image fixe. C'est le cas dans les 61 scènes.

**Diagnostic.** La section « Fluidité » donne maintenant pour la tête de lecture le nombre de sauts, le délai médian et 9 fois sur 10, et combien d'images étaient déjà en mémoire.
