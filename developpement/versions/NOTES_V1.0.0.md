# Cuvio V1.0.0 — exécutable et installateur

- **Cuvio-Setup.exe** (Inno Setup) : assistant Windows classique, installation par utilisateur
  sans droits administrateur, raccourcis Bureau et menu Démarrer, désinstallation dans les
  Paramètres. Python 3.12 intégré, FFmpeg intégré, modèles d'IA téléchargés au premier lancement.
- **Cuvio.exe** : petit lanceur natif (icône Cuvio) qui démarre le moteur intégré.
- **CONSTRUIRE_INSTALLATEUR.bat** : fabrique l'installateur sur un PC Windows (script dans
  `developpement/installateur/`). Option `-AvecCles` pour un build personnel.
- **Clés Pixabay / Freesound** sorties du code : `resources/default_keys.json`, retiré de
  l'installateur public (le public saisit ses clés dans Claude › Clés des banques d'images).
- `cuvio.firstrun` : télécharge en tâche de fond transcription, traduction et bibliothèques GPU.
- Racine allégée : `aide/` (diagnostic, sous-titres, licences tierces).

À faire hors code : vérifier la marque « Cuvio » (INPI/EUIPO/USPTO), le domaine, la licence GPL
de FFmpeg pour la diffusion, et tester l'installateur sur plusieurs PC.
