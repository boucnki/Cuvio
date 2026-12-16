# Validation CutDeck V0.4.7.6.4

## Onglet Texte simplifié

- Réglages classés en trois niveaux repliables : **Basiques** (police, taille,
  gras/italique, alignement, couleur, casse, durée), **Simples** (contour,
  ombre, fond), **Avancé** (espacement, interligne, largeur, dégradé, second
  contour, relief 3D, lueur, ligne décorative).
- Plus aucune valeur en px : les effets sont des intensités de 0 à 100 %
  relatives à la taille du texte (« Moyen · 30 % »). Agrandir le texte garde
  le même rendu. L’ombre se règle par Direction / Distance / Douceur.
- Chaque effet a une case à cocher ; ses réglages n’apparaissent que s’il est
  actif. Activer un effet le rend visible immédiatement.
- Position en % de l’image (0 % = centre, ±50 % = bord) + grille de
  placement 3×3. Les transformations rares (étirement, masque, flou de
  mouvement) sont dans « Transformations avancées », repliées.
- Les projets et presets existants sont relus sans dérive (test sur tous les
  presets intégrés) ; le modèle stocke toujours des pixels.

## Animation manuelle (keyframes)

- Barre « Animation manuelle » : ◀ point précédent · ◆ Ajouter un point ·
  ▶ point suivant · Supprimer · type de mouvement (Douce / Linéaire / Fixe) ·
  Tout effacer. Un point mémorise position, taille, rotation et opacité.
- Une fois un point posé, déplacer le titre dans le lecteur ou changer une
  valeur ailleurs dans le temps crée automatiquement un nouveau point.
- Vérifié à l’export réel : titre animé de −200 à +200 px en 2 s, centre
  mesuré à x = 131 / 313 / 494 sur 640 px (attendu 120 / 320 / 520).

## Onglet Effets

- Le cadre de réglages (Vitesse, Répétitions, Direction) ne s’étire plus ;
  la zone d’onglets prend la hauteur de l’onglet affiché.
- Correctif : la feuille de style des vignettes était invalide (`}}`), la
  vignette active n’était jamais encadrée en bleu.
- Dans le panneau gauche, les effets d’animation sont dans une section
  repliée ; l’onglet Texte de l’inspecteur ne duplique plus l’éditeur.

## Sous-titres

- `ExportEngine._build_audio_filter_script` rétabli : la transcription
  échouait avant Whisper (`AttributeError`).

## Tests

- 164 tests réussis (8 nouveaux dans `tests/test_title_simple_editor_v04764.py`).
- L’interface Windows réelle reste à vérifier à l’œil.
