# CutDeck V0.18.3 — Claude aux commandes de tout CutDeck

Notes de la V0.18.2 : `developpement/versions/NOTES_V0.18.2.md`.

Ton retour : le montage long est bien, le Reel manque de dynamisme, et surtout Claude n'utilise pas tout le logiciel. Claude le disait lui-même : il n'avait jamais vu l'onglet IA, il ne regardait pas les rushs, il n'utilisait ni les photos, ni les transitions, ni « Autre moment », et il répétait les mêmes sons et effets.

## Ce que j'ai vu dans tes deux vidéos

- **Montage long (1 min 30)** : bonne histoire, les sous-titres marchent bien.
  - Beaucoup de plans sont sombres.
  - Un plan paysage garde des bandes noires dans le format vertical.
  - Les titres de chapitre sont petits et fins.
  - La partie « Les attentes » arrive à la toute fin.
- **Reel (38 s)** : les plans durent 2 à 4 s alors qu'un Reel en demande 1 à 2,5.
  - Pas de musique pour porter le rythme.
  - Les zooms reviennent souvent, toujours les mêmes.

## Claude a maintenant tout CutDeck

**L'onglet IA**. Chaque calcul se fait en tâche de fond, et Claude suit son avancement.

- **Autozoom** : des zooms doux pendant la parole, qui suivent le visage. Idéal pour les longs plans face caméra.
- **Stabilisation** des plans qui tremblent.
- **Détourage** de la personne :
  - fond flou, fond de couleur ou fond transparent ;
  - un texte peut passer derrière elle.
- **Cadrage sur un sujet** : Claude suit une personne dans un rush paysage et cadre l'image sur elle. Plus de bandes noires en 9:16.
- **Flou des visages** des inconnus.
- **Silences** : retirés, ou accélérés.
- **Changements de plan** : un rush est coupé à chaque changement.

**Le reste du logiciel**

- **Effets du clip** :
  - vignette, grain, lueur rêveuse, fuite de lumière ;
  - les looks (ciné, chaud, froid, N&B contrasté…), VHS, flou de mouvement, bandes cinéma, cadre photo, censure d'une zone ;
  - l'intensité peut être fixe ou animée.
- **Animations sur mesure** : images-clés de taille, position, rotation et opacité, avec des courbes (poussée lente, travelling, Ken Burns d'une photo…).
- **Incrustations** : image dans l'image, écran partagé, bordure, coins arrondis, modes de fusion, recadrage, miroir.
- **Format de la séquence** : 9:16, 16:9, 1:1 ou 4:5, avec les plans recadrés.
- **Coupes J / L** : la voix déborde sur le plan voisin.
- **Correction des sous-titres** : texte, temps, suppression, mots par ligne, style, hauteur, mot clé en couleur.
- **Musique** :
  - **temps de la musique** : Claude lit les temps, les premiers temps des mesures et les parties (refrain, drop), pour couper et poser les effets dessus ;
  - **montage sur la musique** : la fonction du menu Fichier, pilotée par Claude.
- **Autre moment de ce rush** : même place, autre passage du rush.
- **Chercher une musique sur ton PC** : dans Musique, Téléchargements, Bureau et Documents. Claude te propose ce qu'il trouve.

## Claude sait mieux monter

- **Manuel de CutDeck** : chaque outil, ce qu'il fait, quand s'en servir. Plus des recettes : réaction drôle, révélation, malaise, flashback, changement de lieu, accroche, fin…
- **Méthode réécrite** :
  - regarder **chaque** rush en images (pas seulement la transcription) ;
  - écrire le plan avant de monter (accroche, chapitres, moment fort, fin) ;
  - varier les effets, en mettre moins mais mieux placés ;
  - se servir des photos et des rushs écartés en inserts ;
  - en Short : plans de 0,8 à 2,5 s, musique obligatoire.
- **Relecture du montage** : avant de rendre la main, Claude relit son montage et corrige. La relecture trouve :
  - les plans trop longs pour le style ;
  - les passages où rien ne se passe ;
  - les effets et les sons répétés ;
  - les bandes noires et les plans sans couleur ;
  - les rushs jamais regardés et les photos inutilisées ;
  - l'accroche faible, la musique absente ou trop forte, les sous-titres.
- **« Pas encore fait »** signale aussi les rushs écartés sans être regardés, les photos inutilisées et les bandes noires.

## Export

Ton export « testClaudeM » en 4K vertical a manqué de mémoire sur la carte graphique (4 morceaux à la fois). CutDeck l'a fini sur le processeur, plus lentement. En 4K, CutDeck lance maintenant 2 morceaux à la fois sur la carte.

## À essayer

Rien à réinstaller. Lance CutDeck, puis ouvre une **nouvelle conversation** Claude.

1. « Lis le manuel de CutDeck et la méthode de montage, puis refais le Reel de 30 s à partir de mes rushs : regarde chaque rush, cherche une musique sur mon PC et propose-la-moi, monte sur ses temps, cadre les plans paysage sur la personne, et relis ton montage avant de me rendre la main. »
2. Sur le montage long : « Corrige les plans sombres, enlève les bandes noires, et utilise l'onglet IA là où c'est utile (autozoom sur les plans face caméra, stabilisation des plans qui bougent). »
