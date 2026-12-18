# Cuvio V1.8.0 — sous-titres complets et lecture débloquée

La V1.7.0 n'a pas été publiée : la V1.8.0 la contient (voir plus bas) et corrige en plus
les sous-titres, vérifiés directement sur le PC de Clément (GTX 1650, Cuvio installé).

## Sous-titres sur toute la vidéo
Vidéo de 66 s (Romane) : sous-titres de 2,8 à 27,3 s puis à 57 s, **30 s de parole sans
rien**. Cause reproduite sur le PC : un « indice de ponctuation » (« Bonjour à tous !
Aujourd'hui, je vous explique tout, d'accord ? C'est parti. ») était donné à Whisper à
chaque fenêtre de 30 s ; Whisper le recopiait (« C'est parti. » inventé, 7 fois dans la
vidéo de 16 min) ou remplaçait une fenêtre entière de vraie parole par « Sous-titrage ST'
501 », que Cuvio supprimait ensuite.

- **Plus d'indice recopiable** ; la parole est lue en **passages de 20 s au plus, coupés
  aux pauses** : la ponctuation est aussi bonne, sans invention.
- **Relecture des trous** : une parole repérée qui n'a reçu aucun sous-titre est
  retranscrite seule (passages de 15 s, autres températures). Diagnostic :
  `transcription_gaps_recovered`.
- **« Rapide » réparé** : depuis la V1.4.0, les passages étaient donnés en échantillons au
  lieu de secondes ; « Rapide » échouait (« La transcription a échoué »).
- Mesuré chez Clément sur la vidéo de 66 s : « Précis » 39 s (dont ~18 s de chargement du
  modèle), 20 sous-titres de 2,6 à 61,4 s ; « Rapide » 18 s, 21 sous-titres de 2,6 à 61,3 s.
  « Précis » écrit mieux les noms propres (Aptitude, LLCUR).

## Repris de la V1.7.0

Chez Clément (GTX 1650), la V1.6.0 a rendu la lecture inutilisable : « Chargement de la
lecture… » pendant 25 s, puis 50 s, avec seulement 4 clips.

Cause trouvée dans le diagnostic : la V1.6.0 demandait le décodage NVIDIA (`-hwaccel cuda`)
pour toutes les vidéos. Le clip ARVAL est en **AV1**, un format que la GTX 1650 ne sait pas
lire : FFmpeg restait bloqué sans produire une image, Cuvio attendait 25 s avant de passer au
processeur, et réessayait d'abord 25 s sans la réduction GPU. Les autres clips de la même
fenêtre de lecture (Star Wars) étaient bloqués avec lui. Au processeur, la lecture démarrait
en 0,2 s.

- **Décodage par la carte seulement pour les formats qu'elle sait lire** (H.264, HEVC, VP9,
  VP8, MPEG-2, VC-1). L'AV1 est toujours lu par le processeur (dav1d, rapide), en lecture,
  pour les proxys, l'export, les analyses et l'inversion.
- **Carte abandonnée en 4 s** (avant : 25 s, puis 25 s de plus) : sans première image, le
  processeur prend la main tout de suite, et les vidéos concernées ne repassent plus par la
  carte jusqu'à la fermeture de Cuvio. Le diagnostic note `hardware_decode_stalled`.
- **Sous-titres : « Rapide » par défaut** (large-v3-turbo, par lots), aussi avec une carte
  NVIDIA. « Précis » prenait 5 min 30 pour 16 min de vidéo sur la GTX 1650, trois à quatre
  fois plus longtemps pour un gain minime ; il reste au choix dans la fenêtre Sous-titres.
- La mise à jour 1.6.0 → 1.7.0 installe aussi FFmpeg 8.1 stable (le FFmpeg de développement
  installé par la 1.0/1.1 est encore présent chez Clément).
