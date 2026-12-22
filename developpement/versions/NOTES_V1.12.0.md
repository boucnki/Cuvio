# Cuvio V1.12.0 — carte d'ennui, copier le style d'une vidéo

## Carte d'ennui (menu Séquence > Carte d'ennui…)
- Cuvio écoute et regarde le montage, puis repère où le spectateur risque de décrocher :
  - **blancs** : plus de 0,9 s sans voix ni son (rouge à partir de 1,6 s) ;
  - **plans figés** : même image depuis plus de 4 s avec une caméra fixe (une coupe dans
    le rush lui-même compte comme un changement) ;
  - **voix plate** : les passages parlés les moins vivants du montage ;
  - **hésitations** : « euh », « bah », mots répétés (« je je »), petites phrases reprises
    (d'après les sous-titres mot à mot) ;
  - **début lent** : rien ne se passe avant la 2e seconde.
- Ce qui retient l'attention fait baisser le risque : rires, mots de réaction, effets, sons
  et titres déjà posés, action à l'image.
- Résultat : une **note d'attention sur 100**, une courbe du montage (vert / orange /
  rouge), une **bande orange / rouge sous la règle de la timeline**, et la liste des
  passages (double-clic pour y aller).
- **Corrections en un clic** (la sélection, tout le rouge, ou tout ; un seul Ctrl+Z) :
  couper le blanc en gardant 0,15 s de respiration, couper les hésitations, recouper un
  plan figé toutes les ~5 s entre deux mots avec un zoom alterné (faux changement de
  plan), ou une poussée lente de +8 % sur une voix plate.
- Si tu modifies le montage à la main, la carte s'efface (elle n'est plus juste) :
  « Réanalyser » la refait.

## Copier le style d'une vidéo (menu Séquence > Copier le style d'une vidéo…)
- Choisis une vidéo dont tu aimes le montage (un Short, un vlog, une pub…). Cuvio la
  regarde (3 premières minutes) et te dit ce qu'il a vu :
  - longueur des plans et nombre de changements par minute, et si le début est plus
    nerveux que la suite ;
  - transitions : coupes franches, fondus au noir, fondus enchaînés, flashs blancs ;
  - jump cuts (coupes dans la même scène, style face caméra) ;
  - pauses entre les phrases, fond sonore continu ;
  - sous-titres incrustés : position, taille, couleur, mot par mot ou par phrases ;
  - couleurs : lumineuse ou sombre, saturée ou non, chaude ou froide.
- Tu coches ce que tu veux copier, et Cuvio fait une **nouvelle séquence** (l'original
  reste intact, un Ctrl+Z) : pauses raccourcies comme la référence, plans recoupés à la
  même longueur (avec zoom alterné), transitions dans la même proportion, couleurs
  rapprochées (sans les imposer), sous-titres réglés pareil. Le format de la référence
  (9:16…) est proposé mais pas coché d'office.
- Les styles copiés sont gardés : tu peux les reprendre sur un autre montage sans
  réanalyser la vidéo.

## Claude / ChatGPT
- `attention_map` : la note, les passages et leurs corrections (`fix=rouge` ou `tout`).
- `copy_style` : « monte-le comme cette vidéo » (`path=` la vidéo de référence, ou
  `style=` un style déjà copié).
