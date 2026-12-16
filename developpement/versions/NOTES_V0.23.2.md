# CutDeck V0.23.2 — Import Premiere réparé, recadrage « scène entière »

**15 décembre 2026 · retours de Clément sur la V0.23.1**

## « Deux clips se chevauchent sur la piste V1 »
Après l'import d'un XML de Premiere, CutDeck refusait d'ouvrir la séquence importée, et le message revenait à chaque clic sur son onglet.
- **Les causes :**
  - CutDeck recalculait la longueur des plans à partir de leur vitesse, et les arrondis faisaient déborder un plan d'un micro-seconde sur le suivant ;
  - un plan accéléré au-delà de 800 % (la limite de CutDeck) faisait aussi échouer l'import.
- **Maintenant :**
  - chaque plan garde exactement la place qu'il avait dans Premiere ou Resolve, et les vitesses sont ramenées entre 25 et 800 % ;
  - s'il reste un chevauchement, CutDeck le corrige :
    - quelques images : la fin du plan d'avant est raccourcie ;
    - plus : le plan passe sur une piste libre ;
  - **l'import est « tout ou rien »** : en cas d'erreur, le projet revient exactement comme avant, sans séquence ni médias à moitié importés ;
  - **une séquence déjà abîmée est réparée** quand tu l'ouvres, au lieu d'afficher l'erreur. Le message « Séquence réparée » s'affiche en bas.

## Import des projets Premiere (.prproj)
Ton projet donnait « Aucune séquence avec des plans ». Le lecteur de .prproj suivait un chemin fixe dans le fichier, alors que les versions de Premiere ne rangent pas leurs projets exactement de la même façon.
- Désormais, CutDeck part de chaque plan de la timeline et suit les liens du fichier jusqu'au média, quel que soit l'emboîtement.
- Si rien n'est trouvé, le message dit pourquoi (par exemple des séquences imbriquées, dont les plans ne pointent pas vers un fichier). La structure du projet part dans le diagnostic : seulement les noms des balises, aucun chemin.
- **En attendant :** dans Premiere, Fichier > Exporter > Final Cut Pro XML, puis importe le .xml dans CutDeck. C'est la voie la plus complète, car elle garde aussi la position et l'échelle.

## Recadrage automatique : « scène entière »
Du 9:16 vers le 16:9, suivre une seule personne zoomait beaucoup trop.
- **Nouveau cadrage par défaut, « Scène entière » :**
  - CutDeck garde dans le cadre toutes les personnes (visage et épaules) et ce qui bouge ;
  - il zoome seulement de ce qu'il faut ;
  - quand l'image ne remplit plus le cadre, les bords prennent un **fond flou du plan lui-même** ;
  - la caméra bouge peu et lentement.
- Si le zoom nécessaire est presque celui qui remplit le cadre, CutDeck remplit, pour éviter de fines bandes floues.
- L'ancien mode reste au choix dans la fenêtre (Cadrage > **Suivre un sujet**), pour un gros plan sur la personne principale.
- Le best of recadre aussi en « scène entière ».

## Tests
- 9 nouveaux tests (`test_v0232.py`) :
  - réparation des chevauchements, en vidéo et en audio ;
  - import avec vitesses extrêmes et arrondis ;
  - import qui échoue sans rien laisser derrière lui ;
  - séquence abîmée réparée à l'ouverture ;
  - .prproj rangé autrement, et .prproj sans fichiers ;
  - cadrage « scène entière » comparé à l'ancien mode ;
  - recadrage complet d'un montage vertical en 16:9 ;
  - choix du mode dans la fenêtre.
