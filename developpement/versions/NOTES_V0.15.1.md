# CutDeck V0.15.1 — Retours de la V0.15.0, export plus rapide, retouches du montage musique

Notes de la V0.15.0 : `developpement/versions/NOTES_V0.15.0.md`.

## Corrigé

- **Image impossible à poser au-dessus de la vidéo.** Le bouton G (piste graphique) avait été retiré sur la piste du titre ; ensuite, chaque action affichait « Un titre doit se trouver sur une piste graphique ». Une piste qui porte un titre reste maintenant graphique (le bouton refuse de l’enlever) et un projet resté dans cet état se répare tout seul.
- **Média lâché au milieu d’un clip** : il se pose par-dessus, sur la première piste libre au-dessus (créée si besoin), au lieu de « Déposez le média entre deux clips ».
- **Fréquence des vidéos de téléphone** : une moyenne comme 23,68 ou 25,83 i/s devient 23,976 ou 25 i/s pour la séquence (ton montage musique était à 23,68 i/s).

## Export beaucoup plus rapide (ton export : 38 min pour 3 min 30)

Ton montage musique avait 160 plans pris dans 33 rushs 4K HEVC. L’export ouvrait 57 décodeurs à la fois et, pour les limiter, décodait 693 s de vidéo pour en montrer 209.
- Le montage est coupé en **beaucoup de petits morceaux**, coupés entre deux plans, qui ne décodent que ce qui est montré.
- **Toute la machine travaille** : la moitié des fils du processeur (4 FFmpeg à la fois sur ton PC, 3 au plus avec la carte NVIDIA), le son en même temps.
- Un plan simple (ni zoom, ni position, ni rotation) est calculé directement en YUV, sans image transparente intermédiaire.
- Le son de l’export ne lit plus les rushs coupés (muets) : seulement la musique.
- Tu peux toujours continuer à monter pendant l’export.

## Montage sur la musique

- **Analyse plus rapide** : plusieurs rushs analysés en même temps ; décodage et réduction sur la carte graphique quand c’est possible ; résultat **gardé sur le disque** (une deuxième analyse des mêmes rushs est immédiate, même après avoir relancé CutDeck). Le temps d’analyse s’affiche.
- **Synchro vérifiée sur ta vidéo** : les coupes tombent sur les temps détectés à ±½ image près, et les temps sont à ~30 ms des attaques de la musique. La coupe tombe maintenant sur l’image du temps ou juste avant (jamais après).
- **Visages** : les moments où un visage est grand et tourné vers la caméra sont préférés.
- **Remplir l’image** (case cochée) : un rush horizontal dans un montage vertical n’a plus de bandes noires ; il est agrandi et centré sur le visage.
- **Zooms punch sur les temps forts** (case cochée) : sur le premier temps des mesures énergiques, l’image arrive un peu plus serrée puis se pose (marqués d’un trait blanc sur la bande).
- **Autre version** : mêmes coupes, d’autres moments des rushs.
- **Retouches** : clique un plan sur la bande → « Changer ce plan » (un autre moment, d’un autre rush si possible), « ◀ Coupe plus tôt » / « Coupe plus tard ▶ » (d’un temps).

---

## À tester

1. Ton projet avec la vidéo et le titre : poser l’affiche au-dessus de la vidéo (piste V2 ou lâchée sur la vidéo).
2. Refaire le montage musique avec les mêmes rushs Star Wars : noter le temps d’analyse affiché, puis rouvrir la fenêtre et réanalyser (immédiat).
3. Vérifier les rushs horizontaux (plus de bandes noires) et les zooms punch.
4. Autre version, Changer ce plan, Coupe plus tôt / plus tard.
5. **Exporter le même montage en Discord** et noter la durée (avant : 38 min).
6. Exporter aussi un montage normal (vidéo + titres) pour vérifier que rien n’a changé.

Envoie le diagnostic complet après le test (menu Diagnostic).
