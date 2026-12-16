# CutDeck V0.4.8.5 — consolidation des sous-titres

Base : V0.4.8.4. Seuls les sous-titres sont modifiés.

## Ce qui change
1. **24 à 60 i/s, égalité lecteur/export** :
   - chaque sous-titre et chaque état mot à mot commence et finit sur une
     image de la séquence ;
   - le lecteur et l'export prennent donc la même décision image par image
     (testé à 24, 25, 29,97, 30, 50 et 60 i/s) ;
   - dans deux mots prononcés pendant la même image, c'est le second qui est
     affiché.
2. **Des milliers de sous-titres** :
   - recherche indexée : environ 1 ms par image avec 5000 sous-titres et
     15 000 états karaoké ;
   - le lecteur ne prépare plus que les ~300 couches à venir (la fenêtre
     avance toutes les 45 s) au lieu de tout le projet, ce qui figeait
     l'interface et débordait le cache.
3. **Export incrusté, vertical et 4K** :
   - la piste de sous-titres pré-rendue n'est plus une image pleine taille
     par changement, mais une bande qui contient les sous-titres ;
   - les images sont composées sur 4 fils ;
   - mesure en 4K vertical : **45,6 s → 5,4 s** pour 100 états karaoké ;
   - si un sous-titre dépasse la bande, retour automatique à l'image
     entière ;
   - diagnostic : `subtitle_track_prerendered` (couches, images, bande,
     durée).
4. **SRT et WebVTT** :
   - import SRT tolérant : balises `<i>`, `{\an8}`, numéros absents,
     millisecondes avec un point, blocs cassés ignorés au lieu de refuser
     tout le fichier ;
   - import et export WebVTT : en-tête, NOTE/STYLE, réglages de cue, balises
     `<v>`, `<c>`, entités ;
   - boutons « Importer / Exporter SRT / VTT… ».
5. **Polices manquantes** :
   - une police absente du PC est remplacée par Inter, à l'identique dans le
     lecteur et à l'export ;
   - la galerie affiche un avertissement en orange ;
   - le diagnostic enregistre `subtitle_font_missing`.
6. **Cache** :
   - textures limitées à 4000 images et 3 Go ;
   - seules les 6 dernières pistes pré-rendues sont gardées.

## Tests automatiques
- `tests/test_subtitles_v0485.py` (8 tests, dont 2 exports FFmpeg réels en
  vertical 360×640) :
  - grille d'images et accord lecteur/export image par image ;
  - 6000 sous-titres comparés à un parcours complet ;
  - SRT tolérant et WebVTT ;
  - police absente ;
  - budget disque du cache ;
  - export réel à 24 et 60 i/s : position du texte à ±3 px de ce que
    montre le lecteur, et pastille karaoké qui bouge.
- Suite complète : 231 tests OK.

## À tester sous Windows
1. Projet vertical 4K avec karaoké : comparer le temps de « Préparation de
   la piste de sous-titres » avec la 0.4.8.4.
2. Mettre la séquence à 24 puis à 60 i/s : vérifier que le mot surligné
   change au même moment dans le lecteur et dans l'export.
3. Importer un SRT téléchargé sur Internet et un fichier .vtt (YouTube),
   puis exporter en .vtt.
4. Projet long (plusieurs centaines de sous-titres) : la lecture doit rester
   fluide.
