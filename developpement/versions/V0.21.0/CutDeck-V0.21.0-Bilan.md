# CutDeck V0.21.0 · Bilan des essais

**12 décembre 2026 · Base V0.20.1 Windows · Version à valider sur le poste de montage**

## Ce que révèle le diagnostic

Le projet durait 26 min 08,633 s, en 2160 × 3840 à 30 images/s. La lecture avait une cadence médiane de 29,3 images/s lorsqu’elle démarrait. Quatre images sur 2 164 ont été perdues. Le principal problème sur cette session survient au redémarrage près de la coupe à **15 min 07,833 s**. Trois tentatives n’ont affiché aucune image en 9,8 s, 8,6 s et 5,2 s. Le saut le plus lent a pris 5,266 s.

Pour calculer une transition, le lecteur conserve des informations sur les deux plans. Au point de coupe, le plan précédent alimentait aussi un décodeur vidéo ordinaire, alors que sa partie visible était terminée. Cela pouvait imposer de relire la source depuis le début. La V0.21.0 conserve les deux côtés de la transition et exclut le plan hors champ de la lecture ordinaire. Elle fixe aussi la cadence des deux entrées du filtre FFmpeg de transition. Ce défaut a été reproduit sur des fichiers de test. D’autres causes de ralentissement restent possibles sur les médias d’origine.

## Mesures comparées

Médianes mesurées sur le même environnement Linux, Python 3.12.16, Qt 6.8.3 et FFmpeg 7.1.6. Le décodage vidéo s’effectue sur processeur. La dernière colonne provient d’une deuxième série sur la version livrée. Une valeur plus basse est préférable.

| Opération | V0.20.1 | V0.21.0 | V0.21.0, deuxième série |
|---|---:|---:|---:|
| Première image 100 ms avant la coupe | 218 ms | 202 ms | 232 ms |
| Première image à la coupe | 9 784 ms | 341 ms | 417 ms |
| Première image 100 ms après | 9 410 ms | 237 ms | 291 ms |
| Actualisation de la timeline avec 2 000 sous-titres | 31,49 ms | 1,52 ms | 1,72 ms |
| Calcul de la signature d’un segment de 2 s avec 2 000 sous-titres | 15,42 ms | 0,48 ms | 0,43 ms |

**Première image.** Trois essais à chaque position avec une mire animée H.264 de 916 s, en 160 × 90 à 30 images/s. Deux plans contigus proviennent du même média. Le fondu enchaîné de 800 ms est centré sur 907,833333 s. Le chronomètre inclut la construction de la commande et la production d’une image RGBA 480 × 270 par FFmpeg. Les empreintes de l’image à chaque position concordent entre les deux versions. Le résultat varie avant la coupe. Le gain se concentre sur le point de coupe et l’instant suivant.

**Interface.** Neuf modifications du dernier sous-titre ont mesuré la mise à jour des éléments graphiques, hors affichage à l’écran. Sept essais ont mesuré le calcul qui permet au lecteur de reconnaître une portion déjà rendue. Le code de reproduction se trouve dans `developpement/dev/banc_v0210.py`. Ces chiffres ne prédisent ni la cadence 4K ni la vitesse d’export sur Windows.

## Vérification des cinq transitions du diagnostic

Une mire animée de quatre secondes, répétée dans un fichier H.264 de 26 min 08,633 s, reprend les dimensions, la fréquence et le point de coupe du projet. Pour les cinq effets, FFmpeg a commencé la lecture principale à 907,833333 s et la lecture des deux côtés de la transition à 907,433333 s. Les 12 premières images de chaque aperçu 270 × 480 étaient toutes distinctes. La production de ces 12 images a pris entre 1,91 et 3,34 s par effet sur processeur. Cet essai vérifie le contenu et le point de départ du décodage. La lecture en temps réel sur carte graphique reste à contrôler.

Un autre essai compare l’aperçu à l’export réel pour deux prises synthétiques de 1280 × 720 à 25 images/s. Le banc de CutDeck compare les images à 30 %, 50 % et 70 % de la transition après mise à l’échelle et lissage. Il contrôle également le mouvement et les plans avant et après. Les écarts sont exprimés en niveaux de couleur.

| Transition | Écart maximal des trois comparaisons | Seuil du banc | Résultat |
|---|---:|---:|---|
| Dissolution en points | 5,42 | 6,5 | Conforme |
| Tourbillon flou | 3,02 | 4 | Conforme |
| Zoom punch | 3,06 | 4 | Conforme |
| Volet vers la droite | 2,76 | 4 | Conforme |
| Cercle qui s’ouvre | 2,02 | 4 | Conforme |

## Interface, fiabilité et essais automatisés

- Les fenêtres Qt ont été examinées en 1280 × 710 et en 1536 × 810. Le panneau de titre unique se trouve à droite et les outils IA à gauche. La capture jointe utilise une vidéo de démonstration.
- Un parcours a couvert l’import en arrière-plan, quatre coupes, la création d’un titre, la sélection du plan sous le titre depuis IA, la coupe suivante, la saisie d’un instant et la sauvegarde. Après réouverture, les cinq plans, le texte du titre et la durée ont été retrouvés.
- **1 445 tests locaux distincts ont réussi**, dont 29 nouveaux cas et 986 sous-tests comptés séparément. Trois lots ont validé 423, 560 et 461 tests. Le test de détourage initialement ignoré faute de photo a réussi séparément avec sa photo de référence. Les lots signalent 21 avertissements. Le contrôle des quatre anciens pictogrammes a été adapté aux nouveaux libellés, en conservant la vérification des infobulles.
- Deux relances ont été interrompues par le contrôle automatique en raison de tentatives de connexion à Freesound et à la télémétrie Microsoft. Les derniers tests ont été exécutés avec les connexions réseau bloquées. Les modules de test `test_claude*` et `test_v018*` ont été exclus de ce décompte. Les services en ligne n’ont pas été validés.

## Vérification recommandée sous Windows

Le format des projets et les dépendances Windows sont conservés. Les anciens aperçus et les formes d’onde peuvent se recalculer au premier passage. L’installation Windows, les DLL natives, CUDA sur la GTX 1650, DirectML, la sortie audio et le fichier vidéo d’origine restent à vérifier. Le diagnostic utilise FFmpeg 8.1.1.

1. Extraire le ZIP dans un nouveau dossier et garder la V0.20.1 à côté. Lancer `INSTALLER_CUTDECK.bat`, puis `LANCER_CUTDECK.bat`. Ouvrir une copie du projet.
2. Sur la séquence concernée, utiliser **Ctrl + G**, saisir **15:07,833** et valider. Relancer la lecture à la coupe, puis juste avant et juste après. Vérifier la première image, le mouvement et le son.
3. Essayer **Tout voir**, le glissement dans la vue d’ensemble et **Recentrer**. Vérifier le zoom sous le pointeur avec **Ctrl + molette**.
4. Appuyer sur **T**, créer un titre et le sélectionner. Dans **IA**, choisir le plan sous la tête. Vérifier que le titre reste en place. Exporter un court extrait autour de la coupe et comparer le résultat au lecteur.
