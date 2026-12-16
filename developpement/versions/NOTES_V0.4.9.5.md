# CutDeck V0.4.9.5 — style Podcast (repartie de la 0.4.9.4.1)

Cette version repart de la **0.4.9.4.1** (validée) : la branche 0.4.9.5 → 0.4.9.5.3
générait trop d'images par sous-titre (24 à 25 contre 5 à 6), d'où le lag, et
réservait la largeur finale du mot clé (grand trou entre les mots).
Un seul style est ajouté ici : **Podcast**. Les 17 styles existants ne changent pas.

## Style Podcast (18ᵉ style)
- Inter Regular 58 px, **Majuscule À Chaque Mot**, blanc, ombre douce, sans contour ni fond.
- Aligné à gauche, vers 55 % de la hauteur, 5 mots maximum, entrée et sortie en fondu.
- Mots à venir **gris translucide**, qui passent au blanc quand ils sont prononcés.
- Mot clé en **Black Italic, 2× plus grand**, qui **grossit quand il est prononcé**,
  avec un **balayage bleu** de gauche à droite. Les autres mots de la ligne passent à 0,6×.
- Pas de trou : le mot clé n'occupe sa place agrandie qu'au moment où il est dit.
- Appliquer Podcast **redécoupe en une seule étape** les sous-titres déjà transcrits
  en groupes de 5 mots (annulable). Modifier « mots max » à la main ne redécoupe rien.

## Trois variantes du mot clé
1. **Blanc** : décocher « Balayage » et « Fantôme » ;
2. **Couleur avec balayage** (défaut) : « Balayage » coché (couleur : bouton à côté de la liste des effets) ;
3. **Fantôme** : nouvelle case « Fantôme », le mot clé reste gris translucide.

« Balayage » et « Fantôme » s'excluent. Le moteur accepte maintenant **mots à venir + balayage**
du mot clé en même temps.

## Budget d'images (anti-lag)
- Podcast : **13 images par sous-titre** de 5 mots (24 en 0.4.9.5.3, 6 pour Emphasis).
- Deux réglages internes de style, `fade_steps` et `grow_steps` (4 par défaut = comportement
  d'avant), limitent le nombre d'étapes d'un fondu et d'une croissance. Podcast utilise 2 et 2.

## À tester sous Windows
1. Appliquer **Podcast** sur la vidéo de test : la lecture doit être fluide (diagnostic : « Fluidité »).
2. Vérifier l'absence de trou entre « De » et « Novembre. », et le grossissement du mot clé.
3. Essayer les trois variantes (Balayage / Fantôme / aucune).
4. Exporter et comparer avec le lecteur.
5. Si la taille ne convient pas : champ « Mot clé % » (200 % par défaut).

Validation : 287 tests réussis (dont 9 nouveaux pour Podcast).
