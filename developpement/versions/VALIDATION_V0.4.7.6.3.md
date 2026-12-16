# Validation CutDeck V0.4.7.6.3

## Nouvelle galerie Effets

Les menus déroulants des animations de titre ont été remplacés par une
interface visuelle commune au panneau Texte et à l'onglet Effets contextuel.

- composition actuelle Entrée / Accent / Sortie visible en tête ;
- 34 animations conservées : 17 entrées, 6 accents et 11 sorties ;
- grille fixe de deux vignettes par ligne ;
- illustration statique légère du mouvement, sans lecture vidéo en arrière-plan ;
- nom et description courte pour chaque animation ;
- badge ACTIF sur la vignette sélectionnée ;
- bouton Retirer indépendant pour chaque catégorie ;
- directions gauche, droite, haut, bas, rotation et ancrage présentées par
  des boutons fléchés, sans menu caché.

Les aperçus sont dessinés en mémoire une seule fois lors de la construction du
panneau. Ils ne lancent aucun décodeur et n'ajoutent donc aucun délai à la
lecture avec la barre Espace.

## Vitesse et répétitions

Le champ technique de durée en images n'est plus le contrôle principal :

- vitesse réglable de 25 % à 400 % ;
- 100 % correspond au rythme historique de chaque animation ;
- une vitesse plus élevée réduit la durée calculée ;
- les accents peuvent être joués de 1 à 8 fois ;
- la durée totale calculée reste affichée à titre informatif ;
- Entrée et Sortie restent à un seul passage afin d'éviter les apparitions ou
  disparitions multiples involontaires.

La durée continue d'être enregistrée dans l'ancien contrat en images afin de
préserver la compatibilité. Les nouveaux champs `speed_percent` et
`repetitions` sont stockés dans les paramètres JSON déjà extensibles du slot.

## Lecteur et export

Le même repli de progression est utilisé par le runtime Python du lecteur et
par les expressions FFmpeg de l'export. Chaque cycle commence et se termine
sur la valeur manuelle du titre ; aucune propriété ni keyframe n'est réécrite.

Validation FFmpeg réelle de Shake ×3 :

- 120 images produites ;
- centre horizontal mesuré de 310,5 à 326,5 pixels ;
- 22 passages autour de la position centrale ;
- aucun échec du graphe `mod()` utilisé pour les répétitions.

## Compatibilité et tests

- schéma projet V2 inchangé ;
- ABI et DLL DirectWrite inchangées ;
- anciens slots sans vitesse explicite interprétés à partir de leur durée ;
- ancien comportement Breathing conservé tant que l'effet n'est pas édité ;
- sélection stable des transitions vidéo inchangée ;
- galerie vérifiée sans suppression d'animation ;
- tests de durée, bornes, sérialisation, répétitions lecteur/export et interface
  empaquetée ajoutés à la suite automatisée ;
- 142 tests réussis et 5 tests Qt ignorés faute de PySide6 dans l'environnement
  Linux de validation.

La validation Qt visuelle finale reste à effectuer sur Windows, où PySide6 et
le rendu DirectWrite sont disponibles.
