# Validation CutDeck V0.4.7.6.5

## Corrections visuelles des titres

- **Lueur et ombre floue** : le moteur empilait 48 (lueur) ou 9 (ombre)
  copies décalées du texte ; agrandi (titre à 899 %), cela donnait des
  paquets/du bruit. Elles sont maintenant calculées par un vrai flou gaussien
  à partir de la silhouette du texte (contour compris), pour la DLL
  DirectWrite comme pour le moteur Qt. Même cadre, même ancrage.
- **Flou de mouvement** : couleurs pondérées par la transparence (plus de
  liseré sombre), jusqu’à 25 échantillons + lissage (plus de copies
  visibles), marge transparente ajoutée (la traînée n’est plus coupée),
  valeur proportionnelle à la résolution (aperçu = export).
- **Cases à cocher** visibles sur le thème sombre (bordure claire, coche
  blanche sur fond bleu), dans toute l’application.

## Annuler mes modifications

- Bouton « ↺ Annuler mes modifications » en haut de l’onglet Texte et du
  panneau gauche : remet le titre tel qu’il était lors de sa première
  sélection (texte, style, position, keyframes, effets), en une seule étape
  d’historique. La place sur la timeline est conservée. Ctrl+Z annule
  l’annulation.

## Diagnostic

- Chaque modification est journalisée en **avant → après** (`project_edit`)
  au lieu d’une copie complète du projet ; instantané complet toutes les 40
  modifications et à la demande. Le journal de 10 Mo garde ainsi beaucoup
  plus d’historique.
- LISEZ-MOI : version CutDeck, version et chemin de FFmpeg, moteur de
  titres, écran ; section « ACTIONS RÉCENTES » lisible ; titres détaillés
  (style différent du défaut, effets, keyframes) ; résumé des erreurs des
  sessions précédentes avec la version concernée.

## Tests

- 170 tests réussis (6 nouveaux dans `tests/test_title_fx_restore_v04765.py`).
