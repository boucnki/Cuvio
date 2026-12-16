# CutDeck V0.10.10 — Fin de la V0.10 : vitesse, rembobinage, coupes J / L

## Vitesse (onglet Propriétés, section VITESSE)
- Les boutons vont maintenant de **25 % à 400 %**.
- **Rampes**, à partir de la tête de lecture :
  - **Ralenti dramatique** : la vidéo ralentit jusqu'à 25 % autour de la tête de lecture, reste au ralenti, puis repart (effet « slow-mo » d'action) ;
  - **Accélère ↗** : de plus en plus vite, jusqu'à 400 %, jusqu'à la fin du clip ;
  - **Ralentit ↘** : de plus en plus lent, jusqu'à 25 %.

  Le clip est découpé en petits morceaux de vitesses différentes, calés sur les images. Les clips suivants de la piste se décalent. Un seul Ctrl+Z annule tout.

## Lire à l'envers
- **⟲ Inverser** : le clip est lu à l'envers. La version inversée est préparée en arrière-plan (quelques secondes, l'avancement s'affiche en bas), avec le son inversé. Recliquer remet le clip à l'endroit.
- **⏪ Rembobinage** : à la tête de lecture, les 2 dernières secondes repassent à l'envers en accéléré (×3), avec un effet VHS, un tremblement et un son de cassette qui rembobine. Ensuite, la vidéo reprend depuis ce moment. Les clips suivants de la piste se décalent.

## Coupes J / L (onglet Propriétés, section AUDIO)
- **Coupe J ⟵** : on entend le plan avant de le voir. Son son commence pendant la fin du clip précédent.
- **Coupe L ⟶** : le son du plan continue pendant le début du clip suivant.
- **Décalage** : 1 s par défaut, de 0,2 à 5 s.
- Les sons des deux clips sont placés sur une piste audio (A1, A2…), avec un court fondu au raccord. Le clip vidéo affiche « SON DÉTACHÉ ».
- **Détacher le son** : sépare seulement le son d'un clip, pour le déplacer ou le couper à part.

Il faut des images en trop dans le fichier d'origine (avant le début du clip pour une coupe J, après la fin pour une coupe L). Sinon, CutDeck te le dit.

## Correctifs
- **Onglets de l'inspecteur** : ils passent à la ligne quand la place manque. Tous restent visibles, plus besoin de faire défiler.
- **Ré-allonger un clip coupé** : tirer le bord s'arrête maintenant au début du montage ou au clip voisin, au lieu de refuser avec un message faux (« Raccourcissement impossible »).
- **Lecteur et ralenti** : en partant du milieu d'un clip ralenti, le lecteur montrait parfois l'image suivante. Il montre maintenant la même image que l'export.
