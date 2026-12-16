# CutDeck V0.4.8.3.1 — correctifs sous-titres

Base : V0.4.8.3. Seuls les sous-titres et la transcription sont modifiés.

## 1. Modèle téléchargé une seule fois
- Le modèle reste dans `%LOCALAPPDATA%\CutDeck\models\whisper`, hors du dossier
  de version : toutes les versions suivantes le réutilisent.
- L'installateur le télécharge (≈1,6 Go) **seulement s'il est absent**
  (`CUTDECK_SKIP_MODEL_DOWNLOAD=1` pour sauter l'étape).
- Une fois présent, CutDeck le charge hors-ligne (`local_files_only`), sans
  interroger Hugging Face à chaque lancement.

## 2. Carte graphique NVIDIA
- Cause (diagnostic V0.4.8.3) : carte détectée, mais `cublas64_12.dll` absent,
  donc retour au processeur après un premier chargement inutile.
- L'installateur installe une seule fois cuBLAS 12 + cuDNN 9 dans
  `%LOCALAPPDATA%\CutDeck\Runtime\GpuCuda12`, en dehors du moteur Python, donc
  conservés par les versions suivantes. La version de cuDNN est alignée sur
  celle fournie par CTranslate2.
- Au lancement, CutDeck ajoute ces dossiers avant de charger Whisper. La carte
  n'est choisie que si les bibliothèques sont présentes. Sinon, le processeur
  est utilisé directement, sans double chargement.
- Diagnostic : `transcription_gpu_check` (nom de la carte, pilote,
  bibliothèques trouvées, raison).

## 3. Lecture qui saccade avec des sous-titres
- Cause : en 4K, chaque nouveau sous-titre était dessiné puis décodé pendant la
  lecture, sur le fil d'affichage (jusqu'à 532 ms de blocage).
- Désormais :
  - pendant la lecture, l'affichage ne dessine **jamais** un sous-titre
    lui-même ;
  - un fil d'arrière-plan prépare les 6 prochains sous-titres, déjà décodés,
    puis tous les autres, dès qu'une transcription ou un style change.

## 4. Nombre de mots par sous-titre
- Fenêtre Sous-titres : « Mots par sous-titre » (Auto, ou de 1 à 12) et
  « Lignes » (1 ou 2).
- Changer la valeur redécoupe **immédiatement** les sous-titres transcrits, à
  partir des minutages mot par mot gardés par Whisper : pas de nouvelle
  reconnaissance. Une seule annulation (Ctrl+Z) suffit.
- Le découpage coupe de préférence à la ponctuation. La ponctuation isolée
  (« ! ») reste collée au mot. Les sous-titres modifiés à la main ou importés
  depuis un SRT ne sont pas touchés.
- Le réglage est gardé dans le projet et sert aux transcriptions suivantes.

## Tests automatiques
- `tests/test_subtitles_v04831.py` (9 tests) :
  - limites de mots et de lignes ;
  - redécoupage réversible ;
  - annulation en une étape ;
  - liste déroulante ;
  - carte graphique / processeur ;
  - dossiers persistants ;
  - aucun rendu sur le fil d'affichage pendant la lecture.
- Suite complète : 208 tests OK. Installateur analysé sans erreur par
  PowerShell ; les commandes Python de l'installateur ont été exécutées.

## À tester sous Windows
1. Lancer `INSTALLER_CUTDECK.bat` :
   - le journal doit afficher « Carte NVIDIA détectée : installation
     unique… », puis « Transcription : carte graphique NVIDIA » ;
   - le modèle doit être « déjà présent ».
2. Relancer l'installateur : tout est « réutilisé », sans téléchargement.
3. Transcrire : le diagnostic doit indiquer `device: cuda` et la transcription
   doit être nettement plus rapide.
4. Lire une séquence 4K juste après la transcription : la lecture doit être
   fluide. Au pire, un sous-titre apparaît avec un léger retard au tout début.
5. Mots par sous-titre = 3, puis 1, puis Auto : le changement est immédiat.
   Ctrl+Z revient en arrière.
