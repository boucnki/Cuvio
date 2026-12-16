# CutDeck V0.4.9.6 — les 11 nouveaux styles de sous-titres

Suite de la 0.4.9.5 (Podcast validé). Les 11 styles restants arrivent d'un coup,
avec le même **budget d'images** que Podcast pour éviter le lag : **12 images au
maximum** pour un sous-titre de 4 mots (24 à 25 dans l'ancienne branche 0.4.9.5.3).
Les 17 styles d'origine et Podcast ne changent pas.

## Les styles (29 au total)
| Style | Look | Animation | Images / sous-titre de 4 mots |
|---|---|---|---|
| **Hormozi** | Montserrat Black, majuscules, gros contour noir | chaque mot apparaît avec un pop ; mot clé **jaune** qui grossit | 10 |
| **Bubble** | Poppins Black, double contour noir + blanc, ombre dure | **une couleur par mot** (jaune, blanc, cyan, rose, vert), rebond 0,6 → 1,15 → 1, inclinaison ±3° | 12 |
| **Minimal** | Inter, minuscules, blanc cassé, très discret, en bas | fondu doux de la phrase | 1 |
| **Surligneur** | Montserrat Bold blanc | une **bande de feutre jaune** se trace derrière le mot clé, qui passe en noir | 3 |
| **Pile** | Anton, majuscules, contour noir | **un mot par ligne**, tailles alternées 100 % / 140 %, les mots apparaissent quand ils sont dits | 4 |
| **Mot en boîte** | Montserrat Bold, une **pastille blanche par mot** | la boîte du mot prononcé passe en **bleu**, texte blanc | 4 |
| **Soulignement** | Poppins Bold blanc | un **trait jaune** se dessine sous chaque mot prononcé | 8 |
| **Néon** | Unbounded, majuscules espacées, **lueur cyan** | s'allume en clignotant, puis grésille une fois | 3 à 5 |
| **Documentaire** | Playfair Display, majuscules espacées, ivoire, en bas | fondu lent ; mot clé en **italique** | 1 |
| **Dégradé karaoké** | Poppins Black, mots ternes | chaque mot se **remplit d'un dégradé rose → bleu** pendant qu'il est dit | 12 |
| **Rétro 3D** | Poppins Black Italic crème, **relief rose** | chaque mot claque avec un rebond et une légère inclinaison | 12 |

Chaque style règle aussi sa position et son nombre de mots par sous-titre ; l'appliquer
redécoupe les sous-titres déjà transcrits (annulable en une fois).

## Moteur (sans changer le format du projet)
- **Pop par mot** visuel : le mot grossit autour de son centre **sans pousser les autres mots** ;
  l'espace entre les mots est élargi une fois pour toutes pour qu'ils ne se touchent pas.
- **Palette par mot**, **formes sous les mots** (boîtes, bande de surligneur, soulignement),
  **pile** (un mot par ligne), **clignotement néon**, **remplissage dégradé** suivant la voix.
- Les nouveaux champs d'état ne sont ajoutés **que** pour les nouveaux styles : les anciens
  rendus sont identiques.
- La galerie a maintenant **son propre défilement vertical** (2 rangées visibles) : la
  fenêtre Sous-titres garde sa taille. Les vignettes des nouveaux styles montrent le vrai rendu
  mot à mot.
- Diagnostic : nouvelle ligne « Styles V0.4.9.6 » avec le **nombre d'images par sous-titre**
  (pour repérer un éventuel lag).

## À tester sous Windows
1. Transcrire la vidéo de test, puis passer d'un style à l'autre dans la galerie (défilement).
2. Pour chacun : lecture fluide, mots bien placés, rien de coupé ; puis un export.
3. Points à surveiller : pop de Bubble / Rétro 3D (les mots ne doivent pas se chevaucher),
   boîtes de Mot en boîte, bande du Surligneur, Pile en vidéo verticale.
4. Envoyer le diagnostic (sections « Fluidité » et « Styles V0.4.9.6 »).

Validation : 302 tests réussis (15 nouveaux pour ces styles).
