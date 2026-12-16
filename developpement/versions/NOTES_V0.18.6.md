# CutDeck V0.18.6 — Claude va chercher des images, écoute le son et finit le travail

Notes de la V0.18.5 : `developpement/versions/NOTES_V0.18.5.md`.

Claude passe de 59 à 68 outils. Il n'y a rien à réinstaller : redémarre Claude Desktop et ouvre une **nouvelle** conversation.

## Images et vidéos d'internet

- **search_visuals** : Claude cherche des photos et des vidéos libres de droits pour illustrer ce que tu dis (un lieu, un objet, une personne connue). Il voit une planche des vignettes numérotées et choisit en regardant.
- **Banques utilisées** :
  - Openverse et Wikimedia Commons, sans rien régler ;
  - Pexels et Pixabay pour beaucoup plus de vidéos, avec une clé gratuite à coller dans **Claude › Clés des banques d'images…**.
- **Licences** : seules celles qui permettent de modifier et de publier une vidéo, même monétisée, sont gardées. Les « NC », « ND » et « fair use » sont écartés.
- **add_visual** : télécharge le fichier dans le dossier « Visuels web » à côté du projet, note son crédit, l'importe et le pose :
  - plein écran au-dessus du plan, ta voix continue dessous ;
  - en incrustation dans un coin ;
  - en plan sur V1 ;
  - ou seulement importé, sans le poser.

  Une photo reçoit un mouvement lent. Une vidéo est posée muette.

## Le son mesuré

- **listen_audio** : Claude ne peut pas entendre. CutDeck rend le son du montage en trois parties (voix, musique, sons), aux vrais niveaux, et le lui décrit :
  - voix trop faible, ou inégale d'un plan à l'autre ;
  - musique qui couvre la voix ;
  - sons trop forts ou inaudibles ;
  - saturation et silences ;
  - une courbe seconde par seconde.
- **fix_edit actions=[volumes]** : règle la voix de chaque plan vers −19 dBFS et met la musique 15 dB sous la voix.

## Corrections automatiques

**fix_edit** corrige ce que la relecture trouve : trous noirs refermés, bandes noires, volumes, musique sous la voix, sous-titres cachés. La méthode de Claude devient une boucle : relire → corriger → relire, trois tours au plus.

## Cartes animées

**add_card** pose cinq sortes de cartes :
- un intertitre (« Pendant ce temps… ») ;
- un chapitre (« PARTIE 2 » + titre, avec un marqueur pour les chapitres YouTube) ;
- une liste dont les lignes apparaissent une par une ;
- un compteur qui défile (0 → 1 200 km) ;
- une citation.

Le fond peut être le plan flouté, un dégradé de couleur, un voile sombre, ou rien.

## Versions, traduction, publication

- **make_version** : copie le montage dans une nouvelle séquence en 9:16 (Short), 1:1 ou 4:5. Chaque plan est agrandi pour remplir l'image. On peut ne garder qu'un extrait. L'original ne bouge pas.
- **translate_subtitles** : Claude traduit lui-même les sous-titres dans une nouvelle piste de langue, avec les mêmes temps. Sinon, le moteur hors ligne de CutDeck s'en charge.
- **publish_kit** : écrit dans le dossier « Publication » un fichier avec titre, description, chapitres, hashtags et crédits (visuels d'internet, musiques à vérifier). Il fait aussi la **miniature** : une image du montage, plus contrastée, avec ton texte en gros. Claude la voit et peut la refaire.

## Ton style

**use_style** donne à Claude tes « Mes styles » : il peut les lister, les appliquer ou en enregistrer de nouveaux. Avec **learn**, il lit tes projets récents (durée des plans, effets, polices, sous-titres, musique, couleur) pour monter comme toi.

## Petite correction

Juste après une modification, l'image que Claude regardait pouvait être celle d'avant le changement. Il attend maintenant que la nouvelle image soit prête.

## À essayer

Ouvre un projet avec tes rushs, puis demande à Claude :

> Monte un vlog avec mes rushs dans mon style (use_style learn). Illustre ce que je dis avec des images d'internet, ajoute des cartes pour les chapitres, écoute le son et corrige-le, relis le montage jusqu'à ce qu'il soit propre. Fais ensuite la version Short 9:16 et prépare la publication avec la miniature. Termine par un rapport : outils utilisés, ce qui a coincé.

Puis envoie-moi le ZIP de diagnostic, la vidéo exportée et le rapport de Claude.
