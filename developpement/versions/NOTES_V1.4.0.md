# Cuvio V1.4.0 — sous-titres d'une voix sur un fond sonore

## La voix est entendue même sous une musique ou un bruit
- **Nouvelle carte de la parole** : en plus du détecteur de silence de Whisper (Silero),
  Cuvio écoute le son avec YAMNet (fourni) toutes les 0,48 s et garde les passages où l'on
  parle, même couverts par une musique ou un bruit (vent, rue, foule, ventilation). Whisper
  n'écoute que ces passages.
  Mesuré sur une voix française mélangée à une musique **aussi forte que la voix** : 95 % de
  la voix écoutée au lieu de 44 % ; musique **plus forte que la voix** (-6 dB) : 72 % au lieu
  de 0 % ; bruit à -6 dB : 98 % au lieu de 49 %.
- Quand un fond couvre la voix, Whisper garde davantage ses mots incertains au lieu de les
  jeter.
- Langue reconnue sur la voix (les 30 premières secondes de parole), plus sur l'intro musicale.
- Phrases inventées sur un passage où personne ne parle (et dont Whisper doute) supprimées.

## La musique de fond est mise de côté
- Une musique posée **à côté** d'une voix (sous un rush vidéo, sous une voix off) est
  reconnue et retirée de ce que Whisper écoute : seule la voix est transcrite. Le montage
  n'est pas modifié. Une voix off et sa musique dans le même fichier restent écoutées.
- Séquence faite seulement de musique : « Paroles de la musique » (V1.3.0).

## Rapidité
- Carte de la parole : environ 2 s pour 10 min de son (PC à 2 cœurs) ; YAMNet utilise
  plus de fils sur un gros processeur.
- Garde-fou : les versions des bibliothèques de `pyproject.toml` doivent rester celles de
  l'installateur (une montée de version les avait modifiées).
