# CutDeck V0.4.8.4 — mot à mot et animations

Base : V0.4.8.3.1, validée sous Windows (diagnostic du 5/10). Seuls les
sous-titres sont modifiés.

## Analyse du diagnostic V0.4.8.3.1
- **Carte graphique** : GTX 1650 Max-Q détectée, bibliothèques CUDA
  trouvées, `device: cuda`.
- **Modèle** : chargé hors-ligne en 7,4 s ; 21,6 s d'audio transcrits en
  11,7 s.
- **Lecture** : environ 27 i/s en 4K avec les sous-titres, retard maximal de
  44 ms. Plus de saccades.
- **Problèmes de découpage relevés**, tous corrigés :
  - « c'est » compté pour 2 mots (Whisper le coupe en « c » + « 'est ») ;
  - mot isolé en fin de segment Whisper (« que ») ;
  - chevauchement de 40 ms entre deux sous-titres ;
  - coupes après « le / de / pour » ;
  - transcription renvoyée sans ponctuation.

## Nouveautés
1. **Mot à mot**, dans la galerie (fenêtre Sous-titres et inspecteur), via la
   liste « Animation mot à mot » et le bouton « Couleur » :
   - surlignage du mot prononcé ;
   - karaoké (pastille de couleur) ;
   - mot clé (Emphasis) : le mot `*entre étoiles*`, sinon le plus long ;
   - machine à écrire, lettre par lettre au rythme de la voix ;
   - mots qui apparaissent un à un ;
   - mots à venir grisés.

   Les styles Clean, Karaoke, Emphasis, Typewriter et Social Pop activent
   leur effet automatiquement.
2. **Rendu exact** : chaque état est une image composée à partir de rendus
   DirectWrite de même géométrie. Une « sonde » blanche, avec ses effets
   invisibles mais réservés, situe chaque mot et chaque lettre. Le lecteur et
   l'export utilisent les mêmes images.
3. **Minutages Whisper conservés** :
   - corriger un mot garde les minutages : les mots inchangés gardent leur
     temps, le mot corrigé prend celui du mot remplacé ;
   - les étoiles du mot clé ne cassent rien et ne sortent pas en SRT.
4. **Regroupement automatique amélioré** (avec un nombre de mots fixé) :
   - les mots sont recollés (« c'est ») ;
   - le découpage se fait sur toute la transcription, pas segment par
     segment ;
   - les coupes sont choisies par programmation dynamique : pauses,
     « et / mais / parce que » en début de sous-titre, jamais de coupe après
     « le / de / pour » si possible, tailles équilibrées ;
   - aucun chevauchement.
5. **Ponctuation** : en français, une phrase-modèle ponctuée est donnée à
   Whisper (`hotwords`, répétée à chaque fenêtre de 30 s) pour qu'il ponctue
   à nouveau.
6. **Conversion en titres** (« Convertir en titres… ») :
   - un titre modifiable par sous-titre, avec le même texte, le même style et
     la même position ;
   - la piste ST est masquée mais reste disponible pour l'export SRT ;
   - une seule annulation.
7. **Divers** :
   - cache de textures porté de 256 à 4000 images, nettoyé par lots ;
   - images PNG compressées plus vite ;
   - fenêtre Sous-titres compactée (748 px de hauteur minimale au lieu de
     831) ;
   - diagnostic : `effet_mot` et `mots_max`.

## Tests automatiques
- `tests/test_subtitles_v0484.py` (15 tests) :
  - mots recollés ;
  - états qui couvrent toute la durée de chaque effet ;
  - repli quand le texte a été réécrit ;
  - couches et état actif ;
  - mot clé et export SRT ;
  - correction d'un mot ;
  - géométrie des mots ;
  - pastille qui suit le mot ;
  - machine à écrire et apparition progressive ;
  - recoloration des mots ;
  - découpage sur les données réelles du diagnostic ;
  - indice de ponctuation ;
  - conversion en titres avec annulation ;
  - galerie ;
  - piste exportée qui change à chaque mot (FFmpeg).
- Suite complète : 223 tests OK.

## À tester sous Windows
1. Transcrire, puis choisir le style Karaoke : la pastille bleue suit la
   voix dans le lecteur.
2. Exporter : la vidéo exportée doit être identique au lecteur.
3. Tester Typewriter, Emphasis (écrire `*mot*` dans un sous-titre), Social
   Pop et Clean.
4. Changer la couleur avec le bouton à droite de la liste.
5. Corriger un mot mal reconnu : l'effet mot à mot doit continuer.
6. Vérifier si la transcription contient maintenant de la ponctuation.
7. « Convertir en titres… », puis Ctrl+Z.
