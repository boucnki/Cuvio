# CutDeck V0.4.9.1 — optimisation et fin de la partie sous-titres

Base : V0.4.9.0. Seuls les sous-titres sont modifiés.

## Optimisations (mesurées ici sur 60 s de sous-titres Spin + karaoké)
| | V0.4.9.0 | V0.4.9.1 |
|---|---|---|
| Préparation de la piste, vertical 1080 | 20,6 s | **5,5 s** (2,4 s si les textures sont déjà prêtes) |
| Préparation, vertical 4K, textures prêtes | ~15 s | **6,8 s** |

1. **Plus d'images PNG intermédiaires** : chaque image distincte est
   composée une fois (sur plusieurs fils) puis encodée directement.
   L'encodage PNG représentait la moitié du temps.
2. **Piste à fréquence variable** : seules les images où quelque chose
   change sont encodées, environ 600 au lieu de 1800 pour 60 s.
   - L'export garde la dernière image affichée jusqu'à la suivante ;
   - c'est identique, image par image, à une piste complète (testé) ;
   - si PyAV n'est pas disponible, un flux complet est envoyé à FFmpeg, sans
     PNG non plus.
3. **Mot à mot** : les rendus partagés entre les états passent de 10 à 24 en
   mémoire, et la géométrie des mots est gardée en cache.
4. **Export** : la liste des couches n'est plus recalculée deux fois
   (environ 2 s de gagnées avec des milliers de sous-titres).
5. **Fenêtre Sous-titres** : elle ne resérialise plus tous les sous-titres à
   chaque modification du projet quand ils n'ont pas changé.

## Finitions
- **Export** :
  - case « Incruster les sous-titres dans la vidéo », sans modifier le
    projet ;
  - case « Créer aussi le fichier de sous-titres » (.srt ou .vtt), écrit à
    côté de la vidéo.
- **Placement rapide** : boutons Haut / Centre / Bas.
- **Inspecteur compact** : les nouvelles listes ne l'élargissent plus
  (280 px au minimum).
- **Diagnostic** : l'entrée, la sortie et la vitesse apparaissent dans la
  ligne de la piste ST.
- **Guide utilisateur** : `GUIDE_SOUS_TITRES.md`.

## Tests automatiques
- `tests/test_subtitles_v0491.py` (5 tests) :
  - piste à fréquence variable identique à la piste complète ;
  - options d'export (incrustation désactivée, fichier .vtt) ;
  - options absentes sans sous-titres ;
  - largeur de l'inspecteur et placement rapide ;
  - fenêtre sans resérialisation.
- Suite complète : 245 tests OK.

## À tester sous Windows
1. Exporter un projet vertical 4K avec karaoké et une animation d'entrée :
   noter la durée de « Préparation de la piste de sous-titres » (elle est
   aussi dans le diagnostic).
2. Exporter avec « Incruster » décoché et « .srt » coché : la vidéo doit
   être sans sous-titres, et le .srt doit se trouver à côté.
3. Utiliser Haut / Centre / Bas.
