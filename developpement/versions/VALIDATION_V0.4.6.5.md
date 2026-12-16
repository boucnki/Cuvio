# Validation CutDeck V0.4.6.5 — titres nets et manipulation directe

## Correctifs livrés

- le panneau Texte de gauche reflète désormais le titre sélectionné et écrit
  dans le même modèle que l’inspecteur de droite ;
- les modifications de texte, police, taille, style, alignement, couleur et
  durée sont synchronisées dans les deux sens via le projet ;
- le texte n’est plus incrusté dans le flux d’aperçu Auto 480×270 ;
- le lecteur compose la texture native pleine résolution au-dessus de chaque
  image vidéo, y compris pendant la lecture ;
- la texture reste celle du cache partagé avec l’export ;
- chaque image de lecture transporte sa position temporelle exacte afin que le
  titre affiché ne puisse pas retarder d’une image ;
- un clic gauche sur un titre visible le sélectionne dans la timeline ;
- le cadre bleu suit les limites réellement opaques du texte ;
- l’intérieur déplace le titre, les quatre coins changent son échelle et la
  poignée supérieure règle sa rotation ;
- une manipulation continue ne crée qu’une entrée dans l’historique Annuler.

## Vérifications effectuées dans l’environnement de livraison

- compilation Python complète de `src` ;
- 7 tests de modèle/cache/parité existants réussis ;
- tests supplémentaires fournis pour la synchronisation du panneau gauche, la
  sélection/déplacement dans le lecteur et l’absence de titre pixellisé dans le
  flux basse résolution ;
- aucune modification du chemin d’export final ni du format projet V2.

## Recette Windows recommandée

1. Créer un titre avec `T`, puis cliquer sur ses lettres dans le lecteur.
2. Le déplacer par l’intérieur, le redimensionner par chaque coin et vérifier
   qu’une seule action apparaît dans Annuler.
3. Modifier police/couleur à gauche, puis à droite, et confirmer l’égalité des
   valeurs des deux côtés.
4. Lire en qualité Auto puis 100 % : les contours du texte doivent rester nets.
5. Exporter une image ou une courte vidéo et comparer position, échelle,
   rotation et opacité au lecteur.
