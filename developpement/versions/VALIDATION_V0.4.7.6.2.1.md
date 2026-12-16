# Validation CutDeck V0.4.7.6.2.1

## Défaut corrigé

Six styles intégrés pouvaient sembler entièrement transparents après un fort
agrandissement ou un déplacement du titre :

- Mono discret ;
- Documentaire ;
- Lower third ligne ;
- Lieu minimal ;
- Date mono ;
- Chapitre éditorial.

Les journaux fournis confirment que les huit polices embarquées étaient bien
chargées et qu'aucun échec DirectWrite n'avait eu lieu. Le point commun était
un alignement à gauche à l'intérieur d'une texture transparente occupant entre
58 % et 72 % de la largeur de la vidéo. Comme le compositeur centre la texture
complète, un déplacement et une échelle élevés pouvaient envoyer les glyphes
hors du cadre alors que le clip titre continuait d'exister.

## Correction

Les six presets utilisent maintenant un ancrage typographique centré. Leurs
polices, tailles, couleurs, ombres, espacements et lignes décoratives restent
inchangés. Appliquer un style ne réinitialise jamais :

- la position ;
- l'échelle uniforme ou X/Y ;
- la rotation ou l'opacité ;
- les keyframes ;
- les animations Entrée / Accent / Sortie.

Les anciens projets ne sont pas migrés ni réécrits : leurs styles enregistrés
restent identiques. Seules les prochaines applications de ces presets intégrés
reçoivent la correction.

## Validation automatisée

- les six presets corrigés gardent leur zone peinte autour de l'ancre ;
- le déplacement et l'échelle extrêmes reproduits depuis le diagnostic sont
  préservés pendant l'application successive des six styles ;
- les animations sont préservées ;
- le contrat projet V2 recharge exactement chaque style ;
- les tests historiques du catalogue, des titres, du lecteur et de l'export
  restent exécutés sans régression.
