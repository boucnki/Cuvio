# CutDeck V0.4.9.0 — animations de mouvement des sous-titres

Base : V0.4.8.5. Seuls les sous-titres sont modifiés, plus un correctif
d'arrondi dans le moteur d'animation des titres (voir point 5).

## Nouveautés
1. **Entrée et sortie animées**, dans la galerie (fenêtre Sous-titres et
   inspecteur) : listes « Entrée » et « Sortie », et réglage « Vitesse »
   (25 à 400 %).
   - Entrées : Fade, Slide, Zoom, Pop, Rise & Settle, Reveal, Drop,
     Bounce, Whip, Spin, Blur, Elastic, Swing, Flip, Spiral.
   - Sorties : leurs équivalents.
2. **Chaque style a son mouvement** (les références Typulse) :
   - Spin tourne ;
   - Arch rebondit ;
   - Kinetic Blur, Slide et Speed Italic arrivent en trombe avec une traînée ;
   - Slant se dévoile de gauche à droite ;
   - Creator Impact claque (élastique) ;
   - Marker, Comic, Emphasis et Social Pop font un « pop » ;
   - Block apparaît en fondu ;
   - Black & White monte doucement ;
   - Clean, Karaoke et Typewriter restent sans mouvement (leur effet
     mot à mot suffit).
3. **Compatible avec le mot à mot** : l'animation suit l'horloge du
   sous-titre. En karaoké, la rotation de Spin continue pendant que la
   pastille avance, elle ne redémarre pas à chaque mot.
4. **Lecteur = export** :
   - le lecteur utilise le moteur d'animation des titres, déjà validé ;
   - l'export prépare une image pour chaque image vidéo pendant les
     mouvements, avec les mêmes calculs (taille, rotation, opacité, recadrage,
     flou directionnel) ;
   - la bande pré-rendue s'agrandit pour couvrir tout le trajet ;
   - le reste du temps, l'image fixe est réutilisée, ce qui garde l'export
     rapide.
5. **Correctif** : à 30 i/s, l'image 4 tombe à 133 333 µs, soit 3,99999
   images. Le moteur d'animation affichait donc l'image 3 deux fois, ce qui
   donnait une légère saccade, titres compris. Ajout d'une tolérance d'une
   microseconde.

## Tests automatiques
- `tests/test_subtitles_v0490.py` (9 tests) :
  - réglages et validation ;
  - mouvements des styles ;
  - horloge commune aux états mot à mot ;
  - durées en secondes et vitesse ;
  - fenêtres d'entrée et de sortie ;
  - absence de mouvement ;
  - galerie avec annulation ;
  - 2 exports FFmpeg réels :
    - Whip : le texte suit la position du lecteur à ±6 px image par image,
      puis se pose au centre ;
    - Spin + karaoké : le texte tourne, puis la pastille avance.
- Suite complète : 240 tests OK.

## À tester sous Windows
1. Choisir Spin, Arch, Kinetic Blur et Creator Impact : regarder l'entrée
   dans le lecteur, puis exporter et comparer.
2. Mettre une sortie (Fade Out, Zoom Out) et régler la vitesse.
3. Spin avec le karaoké : la rotation ne doit pas redémarrer à chaque mot.
4. Les titres animés classiques ne doivent pas avoir changé (le correctif
   d'arrondi les rend seulement plus réguliers).
