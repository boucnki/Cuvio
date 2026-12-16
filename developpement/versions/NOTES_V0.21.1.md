# CutDeck V0.21.1

**13 décembre 2026 · version Windows à valider sur la machine de montage**

La V0.21.1 réunit deux versions :
- la V0.21.0, qui rend la navigation, les titres et le panneau IA plus pratiques et corrige le gel de la lecture près d'une transition ;
- la V0.20.2, qui traite les transitions posées dans un même plan.

## Se déplacer sans perdre sa position

La bande à côté des onglets de séquence garde le montage entier à l’écran. Le cadre clair représente la partie visible. La ligne rouge marque la tête de lecture. Cliquez pour changer d’instant ou faites glisser le cadre pour inspecter une autre zone en gardant la position de lecture.

| Action | Commande |
|---|---|
| Aller à un instant | Ctrl + G, puis 90 ou 1:30 et Entrée |
| Zoomer autour du pointeur | Ctrl + molette |
| Parcourir le temps | Maj + molette |
| Déplacer la vue librement | Clic molette maintenu et glisser |
| Changer la hauteur des pistes | Alt + molette |
| Afficher toute la durée | Tout voir |
| Afficher les pistes en hauteur | Toutes les pistes |
| Retrouver la tête de lecture | Recentrer |
| Rejoindre la coupe précédente ou suivante | ↑ ou ↓ |
| Aller aux extrémités de la séquence | Début ou Fin |

Le premier ajout d’un long clip ajuste la vue. En pause, un clic près du bord de la règle conserve la zone affichée. Le suivi pendant la lecture reste disponible. La barre du montage comporte une aide et un menu pour les pistes.

## Créer un titre et le retrouver

L’onglet **Texte** est à droite. Il regroupe saisie, styles, police, couleur, durée et placement. Avec **T**, cliquez dans le lecteur pour poser un titre. Le bouton **Ajouter au centre** le place directement. Sélectionnez un titre pour le modifier. Les animations restent accessibles dans le même inspecteur. Un brouillon est conservé pendant l’édition d’un autre titre. La taille initiale s’adapte aux petites définitions.

## Choisir un outil IA

Les filtres **Son**, **Image** et **Sujet** réduisent la liste des huit outils. Chaque carte précise l’action. Le panneau explique la sélection attendue et propose de choisir le clip sous la tête. Le retour aux cartes restaure la largeur du panneau. Les détections de silences et de scènes devenues obsolètes après une modification du plan sont écartées. Un réglage différé du détourage reste lié au plan d’origine.

## Transitions dans un même plan (V0.20.2)

Les volets, iris et fondus créatifs qui « ne s'appliquaient pas » étaient bien rendus. Ils étaient posés dans un seul rush coupé en deux : la même prise continue des deux côtés de la coupe, donc les deux images à mélanger étaient presque identiques et rien ne se voyait.

- **Côtés figés :** sur une coupe dans un même plan, A s'arrête sur sa dernière image et B part de sa première, au lieu de lire tous les deux la suite de la prise.
- **Avertissement :** si vous posez un fondu, un volet ou une forme à cet endroit, la barre d'état le signale et propose une transition Lumière ou Mouvement rapide. Claude reçoit le même avertissement.
- **Coupe évidente :** le message « Placez la tête de lecture sur une coupe » n'apparaît plus quand il n'y a qu'une coupe ou qu'un clip est sélectionné.

## Fluidité et fiabilité

- Le lecteur évite de redécoder le plan précédent depuis le début pour obtenir les images nécessaires à une transition. Les filtres de transition FFmpeg reçoivent une cadence explicite.
- L’import par le bouton **Importer** analyse les fichiers en arrière-plan. L’annulation et le changement de projet empêchent l’ajout au mauvais montage. Un lot importé s’annule en une étape. La recherche par nom apparaît dès le deuxième média.
- La timeline réutilise ses éléments quand la géométrie reste identique. Le calcul du son est limité à deux tâches simultanées et les formes d’onde sont plus détaillées sur les longs plans. Les vignettes partagent les informations du fichier source.
- Les signaux de navigation des fenêtres de transcription et de sous-titres utilisent désormais des temps compatibles avec les montages de plus de 35 min 47 s.
- Les anciens aperçus et les formes d’onde sont recalculés à la demande. Le premier passage sur un projet peut donc demander un peu de temps.

Le format des projets et les dépendances Windows restent inchangés. Pour les détails, voir [le bilan des essais de la V0.21.0](developpement/versions/V0.21.0/CutDeck-V0.21.0-Bilan.md). Les notes des versions précédentes se trouvent dans `developpement/versions/`.
