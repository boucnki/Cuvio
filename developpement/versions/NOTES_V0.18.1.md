# CutDeck V0.18.1 — Claude monte

Notes de la V0.18.0.2 : `developpement/versions/NOTES_V0.18.0.2.md`.

Claude ne fait plus que lire : il monte. Tu lui donnes des rushs, il les analyse, choisit les bons moments, les pose dans une séquence, coupe, ajoute titres, effets, sons, musique et sous-titres, puis vérifie le résultat image par image.

## À faire une seule fois après la mise à jour

Relance **INSTALLER_CLAUDE.bat**. Si tu avais installé le fichier `CutDeck.mcpb` dans Claude › Paramètres › Extensions, glisse aussi le nouveau `CutDeck.mcpb` au même endroit (Claude propose de le mettre à jour). Ensuite, quitte Claude complètement et rouvre-le.

Après ça, c'est la dernière fois : les prochaines versions de CutDeck apportent leurs nouveaux outils à Claude toutes seules.

## Ce que Claude sait faire

- **Analyser les rushs** : ce qui est dit (mots et temps), les silences, les plans, l'intérêt de l'image, le mouvement, les visages, seconde par seconde, et les meilleurs moments. C'est gardé sur le disque : la 2e fois est immédiate.
- **Regarder un rush** : une planche d'images avec les temps.
- **Monter** :
  - poser des passages de rushs à la suite ;
  - retirer des passages (hésitations, silences, ratés) ;
  - couper, déplacer, régler vitesse, volume, taille, couleur et fondus ;
  - supprimer.
- **Habiller** :
  - effets (zoom punch, secousse, flash, VHS…) ;
  - titres avec style et animation ;
  - transitions ;
  - sons et mèmes de l'onglet Sons ;
  - musique à la longueur du montage, baissée quand ça parle ;
  - marqueurs ;
  - sous-titres dans un style (Hormozi, Karaoke…).
- **Le reste de CutDeck** : n'importe quelle commande des menus.
- **Vérifier** : la timeline et l'image du lecteur.

## Toujours sous ton contrôle

- Chaque action de Claude est **une seule étape « Claude : … »** dans Édition : **Ctrl+Z** l'annule. Exemple : 40 plans posés d'un coup s'annulent en un Ctrl+Z.
- Si une action échoue en cours de route, **rien n'est modifié** et Claude reçoit l'explication. Aucune fenêtre d'erreur ne s'ouvre chez toi.
- **Exporter** : Claude ouvre la fenêtre d'export réglée, et c'est toi qui cliques sur Exporter.
- **Écraser un fichier** : CutDeck te demande d'abord.
- En bas à droite, « ● Claude monte… », « ● Claude analyse les rushs… » : tu vois ce qu'il fait.

## À essayer

1. Ouvre un projet avec quelques rushs (ou demande à Claude de les importer depuis un dossier).
2. Dans une **nouvelle conversation** Claude : « Analyse mes rushs et monte une vidéo de 2 minutes avec les meilleurs moments, sans les silences ni les ratés, dans une nouvelle séquence. »
3. Puis : « Ajoute un titre au début, un zoom punch sur la phrase la plus drôle, une musique calme et des sous-titres Hormozi. »
4. Vérifie chaque étape avec Ctrl+Z / Ctrl+Y, puis demande l'export.

L'analyse avec la transcription prend environ 1 min pour 10 min de rushs sur ton PC (la 2e fois : immédiat).
