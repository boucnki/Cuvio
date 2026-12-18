# Cuvio V1.7.0 — la carte graphique ne bloque plus la lecture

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
