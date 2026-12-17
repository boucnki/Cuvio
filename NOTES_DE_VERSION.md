# Cuvio V1.6.0 — toujours la carte graphique la plus performante

Chez Clément (portable Intel UHD + NVIDIA GTX 1650 Max-Q), l'export prenait l'encodeur
Intel Quick Sync au lieu de la NVIDIA, et Windows donnait la carte Intel aux programmes.

- **Préférence Windows « Hautes performances »** : au lancement, Cuvio inscrit son moteur
  Python, FFmpeg, ffprobe et Cuvio.exe comme le ferait Paramètres > Affichage > Graphisme
  (sans droits administrateur). Un choix déjà fait à la main est respecté.
  `CUVIO_GPU_PREFERENCE=0` désactive ce réglage.
- **Encodage** : NVIDIA (NVENC), puis AMD (AMF), puis Intel (Quick Sync) — avant : Intel
  passait avant AMD.
- **Décodage** : quand la voie NVIDIA (CUDA) marche sur le PC, elle est demandée
  explicitement (« -hwaccel cuda ») au lieu de laisser FFmpeg choisir (souvent l'Intel).
- **Lecture des originaux lourds** : avec une carte NVIDIA ou AMD en plus de l'Intel,
  Direct3D 11 (qui suit la préférence) passe avant Quick Sync. Le profil matériel est refait
  au premier lancement.
- **Détourage, suivi (DirectML)** : sur la carte « hautes performances » (avant : carte n°0,
  souvent l'Intel).
- **FFmpeg mis à jour par la mise à jour légère** : la Release publie aussi un paquet
  `Cuvio-FFmpeg-X.Y.Z.zip`, téléchargé seulement quand FFmpeg change. Le FFmpeg de
  développement installé par la 1.0/1.1 (cause probable du refus de la NVIDIA : pilote
  trop ancien pour ce FFmpeg) est remplacé par le FFmpeg 8.1 stable.
- Le diagnostic dit pourquoi la NVIDIA n'encode pas, si c'est encore le cas.
