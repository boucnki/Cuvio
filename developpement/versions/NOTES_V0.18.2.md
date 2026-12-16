# CutDeck V0.18.2 — Claude habille le montage

Notes de la V0.18.1 : `developpement/versions/NOTES_V0.18.1.md`.

Ton retour : le dérushage est bon, mais le montage reste sommaire (pas de zoom, pas d'effet, pas de couleur, pas de fun). Claude avait bien accès aux outils, mais rien ne le poussait à habiller, et chaque effet demandait un appel à part. C'est corrigé.

## Claude sait maintenant qu'il doit habiller

- **Méthode de montage** : Claude la lit avant de commencer. Elle donne le rythme, les zooms, les sons, les mèmes, les titres, la couleur et la musique selon le style : vlog fun (par défaut), Short / TikTok, cinématique ou tuto. Par exemple, en vlog fun : 6 à 10 zooms et 3 à 5 sons par minute, un mème sur les gros moments, une accroche dans les 3 premières secondes.
- **« Pas encore fait »** : après chaque action, CutDeck dit à Claude ce qui manque encore. Par exemple : « couleur : 0/14 plans corrigés », « zooms : 1 plan animé, vise ~6 par minute ».
- **Par lots** : Claude pose tous les zooms d'un coup, puis tous les sons, puis tous les titres. Chaque lot s'annule avec un seul Ctrl+Z.

## Nouveaux outils pour Claude

- **Couleur** :
  - automatique, plan par plan d'après ses images ;
  - plans harmonisés entre eux ;
  - styles : punchy, chaud, froid, cinéma, pastel, noir et blanc ;
  - LUT ;
  - réglages précis.
- **Vitesse** : ralenti dramatique, accélération, décélération, arrêt sur image, rembobinage VHS, plan à l'envers, accéléré d'un trajet.
- **Effets en plus** : zoom alterné (un plan sur deux plus serré), fond flou, Ken Burns sur les photos.
- **Voix propre** sur les plans qui parlent.
- **Musique répétée** jusqu'à la fin du montage, avec des fondus (avant : un seul passage, ou des copies posées à la main).
- **Analyse des rushs** : en plus, le volume du son seconde par seconde et les pics de son, pour trouver les rires et les cris où poser zooms et mèmes.
- **Sous-titres** possibles sans les incruster : Claude s'en sert pour savoir où tombe chaque phrase dans la timeline.

## Export

Ton export « Tclaude.mp4 » s'arrêtait sur « Erreur inattendue pendant l'export », sans détail. Je n'ai pas pu reproduire l'erreur ici : ton montage refait chez moi avec des médias de remplacement s'exporte sans problème. Désormais :
- si ce genre d'erreur arrive pendant l'export en morceaux, CutDeck repasse par le chemin de secours au lieu de s'arrêter ;
- le message dit le type d'erreur ;
- le diagnostic garde tous les détails.

Si ça échoue encore, envoie-moi le ZIP de diagnostic : on saura enfin quoi corriger.

## À essayer

1. Relance l'export de ton projet « test claudk ».
2. Dans une nouvelle conversation Claude : « Monte mes rushs en vlog fun de 1 min 30 : garde les meilleurs moments, puis habille à fond (couleur, zooms, sons, mèmes, titres, musique, sous-titres). »
3. Puis « Fais-en une version Short de 30 s » pour comparer les styles.

Rien à réinstaller : le connecteur reçoit les nouveaux outils tout seul. Ouvre juste une nouvelle conversation Claude après avoir lancé CutDeck.
