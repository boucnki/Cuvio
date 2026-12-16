# Cuvio V1.1.0 — mises à jour, icône, crash corrigé

- **Mises à jour sans tout réinstaller** : Aide › Rechercher les mises à jour… (et avis automatique
  au démarrage, une fois par jour, version installée). Cuvio télécharge un petit paquet de code
  (`Cuvio-Update-X.Y.Z.zip`), vérifie son empreinte SHA256, se ferme, remplace son code (l'ancien est
  gardé en secours et restauré si ça échoue) puis se relance. Le moteur (Python, FFmpeg) n'est pas
  retéléchargé ; s'il change, Cuvio indique de reprendre l'installateur complet.
- La fabrication (`CONSTRUIRE_INSTALLATEUR`) produit maintenant 2 fichiers : `Cuvio-Setup-X.Y.Z.exe`
  et `Cuvio-Update-X.Y.Z.zip` (+ `.sha256`). Les deux partent dans la Release GitHub.
- **Crash à la fermeture corrigé** (WinError 32 sur `test_h264.mp4`) : tous les dossiers temporaires
  tolèrent un fichier encore tenu par FFmpeg.
- **Icône Cuvio dans la barre des tâches** : plusieurs tailles, appliquée à l'application et à la
  fenêtre ; les raccourcis de l'installateur portent le même identifiant (`Cuvio.VideoEditor`), ce qui
  permet aussi d'épingler Cuvio dans la barre des tâches.
- Première installation de la V1.1.0 : à faire avec le nouveau Setup (la V1.0.0 n'a pas encore le
  système de mise à jour).
