# CutDeck V0.4.9.3

Corrections mineures, sans changement du rendu ni des projets existants.

## Timeline : clic sur la règle
Avec « Suivi » activé, cliquer à 15 s pouvait amener la tête de lecture à
~26 s : la vue défilait pendant le clic. Le suivi est maintenant suspendu
pendant le clic/glisser sur la règle, puis reprend au relâchement. La tête
de lecture arrive exactement où vous cliquez.

## Sous-titres : sélection multiple
- Ctrl+clic ou Maj+clic, ou un rectangle de sélection, sur la piste
  sous-titres.
- Suppr ou clic droit → « Supprimer les N sous-titres ».
- Une seule étape d'annulation (Ctrl+Z restaure tout le lot).

## Dossier d'installation rangé
- À la racine : seulement ce qu'il faut pour installer, lancer et lire.
- Les doublons `.cmd` sont retirés (les `.bat` font la même chose).
- Les ~40 fichiers VALIDATION_*.md sont dans `developpement/versions/`,
  l'ancien README dans `developpement/HISTORIQUE_DES_VERSIONS.md`.
- Tests, outils, sources natives et archives sont dans `developpement/`.
- Le dossier `build` (16 Mo, regénérable) n'est plus livré.

Si vous extrayez par-dessus l'ancienne version, supprimez d'abord l'ancien
dossier (ou extrayez dans un nouveau) pour retrouver un dossier propre.
Les projets, le modèle de transcription et le moteur Python sont
conservés : ils sont stockés hors de ce dossier.
