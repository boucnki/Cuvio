# Validation CutDeck V0.4.6.5.2 — stabilisation lecture

## Correctifs livrés

- La première image est peinte avant le démarrage de `QAudioSink` et avant
  l'ancrage de l'horloge commune.
- Le périphérique audio est échantillonné à basse fréquence ; ses corrections
  sont limitées à 20 ms et la position vidéo ne peut jamais reculer.
- Après un blocage du thread graphique, le lecteur choisit la dernière image
  devenue pertinente et supprime uniquement les images déjà obsolètes.
- Une image dont le PTS est antérieur ou égal à la dernière image affichée est
  refusée par le tampon.
- L'audio n'est plus suspendu pour compenser un retard de peinture.
- Les textures et masques alpha des titres sont préparés avant leur première
  apparition pendant la lecture.
- Le périphérique audio est préchauffé pendant le temps d'inactivité initial.
- Les moyennes VFR proches de 23,976/24/25/29,97/30/50/59,94/60/119,88/120
  sont transformées en bases de temps canoniques lors de la création d'une
  nouvelle séquence.

## Validation automatique

- `python -m compileall -q src tests dev`
- `PYTHONPATH=src python -m unittest discover -s tests -v`
- `PYTHONPATH=src python dev/validate_v325_frame_pacer.py`
- `PYTHONPATH=src python dev/validate_v329_stable_selection.py`

Le présentateur simulé reste temps réel sous des blocages de 80, 200 et 65 ms,
sans duplication ni retour arrière, pour 24/25/30/50/60, 29,97 et 59,94 i/s.

## Limites de cette validation

Le conteneur de construction n'est pas Windows et ne fournit pas PySide6. Les
tests GUI sont donc ignorés ici. Cette limite concernait la V0.4.6.5.2 ; la DLL
DirectWrite/Direct2D est désormais intégrée à partir de la V0.4.6.5.3. Un essai sur la machine
Windows cible reste nécessaire pour mesurer le premier Play, écouter la synchro
labiale et vérifier la sortie audio matérielle.
