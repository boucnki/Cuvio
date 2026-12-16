# Validation V0.4.6.3 — cache et compositeur de titres

## Contrat livré

- `TitleClip` et `TitleStyle` sont des objets V2 sérialisés, avec migration
  inchangée des projets V1 et négociation de la fonctionnalité
  `native_titles` uniquement lorsqu'un projet contient au moins un titre.
- La DLL ABI 1 produit une surface BGRA prémultipliée. Le cache la convertit
  atomiquement en PNG RGBA droit, indexé par SHA-256 du texte, du style, de la
  résolution du projet et de l'identité exacte du moteur natif.
- Les générations concurrentes d'une même texture sont fusionnées et le cache
  disque est borné à 256 entrées.
- `append_title_track_layers()` est l'unique compositeur de titres. Le lecteur
  et l'export l'appellent avec la même texture et les mêmes règles de temps,
  position, échelle, rotation, opacité et keyframes communes.

## Résultat automatisé

`PYTHONPATH=src python -m unittest discover -s tests -v`

- 16 tests Python réussis ;
- une seule rasterisation pour deux demandes identiques ;
- sous-graphe FFmpeg du titre strictement identique dans les deux chemins ;
- aller-retour du projet V2 et activation de `native_titles` validés.

Une validation FFmpeg supplémentaire a composé dix images 320×180 dans les
deux chemins. Les deux sorties RGB24 font 1 728 000 octets et partagent le
SHA-256 `879c5aaf7628b17193a8925bed71230b31c278cd22dfed39100b598b9c841e96`.

## Validation Windows restante

La DLL DirectWrite/Direct2D ne peut pas être exécutée dans l'environnement
Linux. `BUILD_NATIVE_TITLES.cmd` doit être lancé sur Windows avant le test
intégré V0.4.6.4 ; il copie maintenant la DLL validée dans `native/bin` et
`resources/native`, emplacement réellement recherché par CutDeck.
