# CutDeck V0.13.3.2 — Correctif : la transcription échouait

Correctif ajouté à la V0.13.3.1. Contient aussi les V0.13.0 à V0.13.3.1, pas encore testées.

**« La transcription a échoué… open() got an unexpected keyword argument 'metadata_errors' »**
- Cause : l'installation a récupéré la toute dernière version de PyAV (19), la bibliothèque qui lit les fichiers son. Elle n'accepte plus une option que le moteur de transcription (faster-whisper) lui passait. Toute transcription échouait, la détection de la langue aussi.
- Maintenant CutDeck lit le son lui-même et le donne au moteur déjà décodé : PyAV n'intervient plus dans la transcription, quelle que soit sa version.
- Installation habituelle : INSTALLER_CUTDECK.bat puis LANCER_CUTDECK.bat.

Tout le reste est inchangé (sous-titres, langues, montage par le texte, qui parle, effets, couleur).
