# CutDeck V0.4.9.9 — options pour tous les styles, couleurs, sous-titres toujours visibles

Retours sur la 0.4.9.8 : certains sous-titres n'apparaissaient pas dans le lecteur (ils
étaient bien à l'export), lag, « Balayage » sans effet sur Pile, couleurs de Bubble et du
Surligneur impossibles à changer.

## Sous-titres qui n'apparaissaient pas dans le lecteur
Ton diagnostic : après plusieurs réglages de Pile (taille du mot clé 110 → 200 %),
jusqu'à **127 images sur 217 n'étaient pas prêtes à temps**. Chaque réglage oblige à
refaire les images, et sous Windows une image 4K mot à mot prend 0,1 à 0,5 s : un seul
fil de préparation ne suivait pas la lecture, et un sous-titre dont aucune image n'était
prête restait **invisible**.
- Les images sont maintenant préparées par **3 fils en parallèle**.
- **La première image de chaque sous-titre est préparée en premier**, les étapes
  d'animation ensuite : un sous-titre n'est plus jamais vide en attendant ses animations.
- Si l'image exacte n'est pas prête, le lecteur affiche **une autre image du même
  sous-titre** (au lieu de rien).
- Simulation avec un rendu lent comme sous Windows (0,3 s par image), Pile, 1ʳᵉ lecture
  juste après un réglage : **110 images sans sous-titre → 0**.
- « Grossit » est maintenant dessiné en agrandissant le mot (comme Podcast) pour **tous les
  styles** : plus de nouveau rendu complet à chaque étape de croissance.

## Les options marchent pour tous les styles
- **Balayage** : la couleur du mot clé le traverse de gauche à droite avec n'importe quel
  style (Pile, Bubble, Hormozi, Minimal, Clean…), pas seulement Emphasis / Podcast.
- **Fantôme** : le mot clé reste gris translucide, quel que soit le style.
- **Fondu** : sur les styles où toute la phrase est affichée d'un coup (Minimal,
  Surligneur, Soulignement, Néon, Documentaire…), les mots **apparaissent en fondu** quand
  ils sont dits ; sur les autres, les changements se font en fondu.
- **Grossit** : si « Mot clé » est à 100 %, cocher « Grossit » le met à 140 % (sinon rien
  ne se voyait).
- **Majuscule À Chaque Mot** : prime désormais sur les styles en MAJUSCULES ou minuscules
  (Pile, Bubble, Hormozi, Minimal…).
- Une animation (balayage, croissance, pop, trait) se termine toujours **avant la fin du
  sous-titre** : un mot clé dit tout à la fin restait à moitié balayé.

## Couleurs : nouveau menu « Couleurs »
Le bouton « Couleur » (qui ne servait qu'à certains effets mot à mot) devient un menu
**Couleurs ▾** qui liste toutes les couleurs du style choisi :
- toujours : **Texte** ;
- **Bubble** : *Couleur du mot 1 … 5* (la palette) ;
- **Surligneur** : *Bande du surligneur*, *Texte surligné* ;
- **Mot en boîte** : *Boîtes*, *Boîte du mot prononcé*, *Texte du mot prononcé* ;
- **Soulignement** : *Trait de soulignement* ;
- **Dégradé karaoké** : *Dégradé début / fin*, *Mots à venir* ;
- mot clé / mot prononcé, pastille karaoké, mots à venir / fantôme selon les options ;
- et selon le style : *Contour*, *Second contour*, *Relief*, *Lueur*, *Fond*, *Ombre*.

## À tester sous Windows
1. Choisir **Pile**, changer plusieurs fois la taille du mot clé, puis lancer la lecture
   tout de suite : tous les sous-titres doivent apparaître.
2. **Balayage**, **Fantôme**, **Fondu**, **Grossit**, **Majuscule À Chaque Mot** sur Pile,
   Bubble, Surligneur.
3. **Couleurs ▾** : changer une couleur de mot de Bubble et la bande du Surligneur.
4. Envoyer le diagnostic (ligne « pas prêtes à temps »).

Validation : 324 tests réussis + recette (styles, export = lecteur, textes aléatoires).
