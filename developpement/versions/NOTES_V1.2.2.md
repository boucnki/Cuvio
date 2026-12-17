# Cuvio V1.2.2 — lecture et export compatibles avec FFmpeg récent

- **Bug corrigé (V1.2.0/1.2.1)** : « Le moteur de lecture a échoué — Unrecognized option
  'filter_complex_script' ». L'installateur embarquait un FFmpeg de développement (« master »)
  qui a supprimé cette option (obsolète depuis FFmpeg 7.0). Cuvio utilise maintenant
  `-/filter_complex <fichier>` (FFmpeg ≥ 7) et garde l'ancienne option pour FFmpeg < 7 ; la
  lecture, l'export, le son et les transitions sont concernés (10 endroits).
- **FFmpeg figé sur la branche stable 8.1** dans la fabrication de l'installateur (plus jamais
  « master », qui change sans prévenir). Les installations existantes gardent leur FFmpeg :
  la mise à jour du code suffit à les réparer.
- Tests : toute la suite a été rejouée avec le FFmpeg « master » de Clément.
