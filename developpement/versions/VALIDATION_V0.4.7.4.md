# CutDeck V0.4.7.4 — performances de lecture et synchronisation audio/vidéo

## Corrigé

### Décalage son/image
Sous Windows, Qt 6.8 renvoie dans `QAudioSink.processedUSecs()` la quantité
d'audio **écrite** dans le tampon WASAPI, pas celle **entendue**. Avec le tampon
de 250 ms de CutDeck, l'horloge vidéo était donc tirée en avant : l'image
précédait le son d'environ 200 à 250 ms (simulation : 246 ms en moyenne).

- nouvelle fonction `audible_audio_position_us()` : position écrite moins l'audio
  encore en file dans le périphérique (`bufferSize - bytesFree`) ;
- réglage manuel optionnel de la latence de sortie (casque Bluetooth, etc.) :
  `QSettings playback/audio_latency_ms` ou variable `CUTDECK_AUDIO_LATENCY_MS` ;
- l'horloge reste monotone et corrigée par petits pas (20 ms au plus).

### Lecture d'une image avec du texte
- **Mélange en RGB** dans la lecture : `overlay` travaillait en YUV 4:2:0 par
  défaut, convertissant chaque calque en YUV puis de nouveau en RGBA à chaque image.
  Résultat : plus rapide et contours des titres plus nets.
- **Image fixe préparée une seule fois** : couleur, LUT, recadrage, mise à
  l'échelle, rotation et opacité fixes sont appliqués avant `loop` au lieu d'être
  recalculés pour chaque image (lecture et export).
- **Cache d'images réduites** : une photo de smartphone n'est plus décodée en
  pleine définition à chaque Lecture / déplacement de la tête.
- `overlay` évalue une position constante une seule fois (`eval=init`).
- Textures de titres converties en ARGB prémultiplié : dessin ~3× plus rapide
  dans le moniteur (jusqu'à 9 dessins par titre avec le flou directionnel).
- Suppression d'un remplissage plein cadre inutile pendant la lecture.

## Mesures (machine de référence 2 cœurs, photo 12 Mpx + titre contour/ombre)

| Cas | Avant | Après |
|---|---|---|
| Image + titre, qualité Plein 1920×1080 | 21–25 i/s | 180–230 i/s |
| Image + titre, qualité 1/2 | 88 i/s | 640–780 i/s |
| Image + titre, Auto | 300–400 i/s | 2 000–3 200 i/s |
| 1re image d'une photo (Auto) | 240–250 ms | 65–100 ms |
| Vidéo 1080p + titre, Plein | 37 i/s | 114–125 i/s |
| Export 5 s d'image 1080p | 6,3 s | 3,3 s (fichier identique bit à bit) |

Banc reproductible : `python dev/bench_playback.py PHOTO.jpg VIDEO.mp4`.

## Tests

120 tests (75 auparavant) :

- `test_timeline_engine_v0474.py` : insertion, raccord, coupe, suppression
  (avec ou sans raccord), déplacement, rognage, vitesse, pistes verrouillées, titres,
  aller-retour projet ;
- `test_undo_manager_v0474.py` : annuler/rétablir, limite, budget mémoire ;
- `test_playback_sync_v0474.py` : position audible, latence, horloge monotone,
  simulation WASAPI (l'ancien calcul reproduit bien le décalage de 250 ms) ;
- `test_preview_performance_v0474.py` : contrats du graphe de lecture (rien de
  coûteux après `loop`, mélange en RGB, `eval=init`, cache d'images, textures
  prémultipliées).

Les validateurs `dev/validate_v0471…`, `v0472…`, `v0473…`, `v325_frame_pacer` et
`v329_stable_selection` passent toujours.

## À vérifier sur Windows

La synchronisation dépend du vrai pilote audio : lancer la lecture d'une vidéo
avec un clap ou un battement de mains et vérifier le son face à l'image. Si un
décalage fixe persiste (casque Bluetooth), le régler avec
`CUTDECK_AUDIO_LATENCY_MS`.
