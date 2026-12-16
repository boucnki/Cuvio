# CutDeck V0.4.9.4 — mise en page mot par mot

Nouveau moteur de sous-titres : chaque mot est rendu séparément (même moteur
DirectWrite), puis CutDeck place les mots lui-même sur une ligne de base
commune. Le lecteur et l'export utilisent les mêmes images.

## Ce qui change pour vous
- **Emphasis : le mot clé est plus gros** (150 %) et passe toujours en jaune
  quand il est prononcé.
- **Nouveaux réglages** dans le panneau Style, sous « Mot à mot » :
  - **Mot clé 100–250 %** : taille du mot clé, pour n'importe quel style ;
  - **Balayage** : la couleur du mot clé traverse le mot de gauche à droite
    (avec l'effet « Mot clé (Emphasis) ») ;
  - **Fondu** : chaque mot change d'aspect en douceur (≈ 0,15 s) :
    surlignage, karaoké, mots grisés, apparition ;
  - **Majuscule À Chaque Mot**.
- **Mots clés automatiques** : CutDeck choisit le mot le plus fort de la phrase.
  Il ignore « le », « est », « pour »…, et un nombre passe en priorité.
  Les `*mots entre étoiles*` restent prioritaires, et on peut en marquer plusieurs.
- **Passage à la ligne** : une ligne trop longue passe à la ligne. Un mot trop
  grand pour l'image réduit tout le sous-titre au lieu d'être coupé.
- **Lecture** : si l'image suivante d'un fondu n'est pas encore prête, le
  sous-titre garde son aspect précédent au lieu de clignoter.

Les autres styles ne changent pas, sauf si vous activez un de ces réglages.

## À tester
1. Style **Emphasis** : le mot clé est gros et devient jaune au bon moment.
2. Cocher **Balayage** : le jaune traverse le mot.
3. Style **Social Pop** + **Fondu** : les mots passent du gris au noir en
   douceur.
4. **Mot clé 200 %** + **Majuscule À Chaque Mot** sur le style Clean.
5. Exporter une vidéo : l'aspect doit être identique au lecteur.

Notes de la version précédente : `developpement/versions/NOTES_V0.4.9.3.md`.
