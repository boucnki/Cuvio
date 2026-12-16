# CutDeck V0.19.1 — Montage multicam automatique

Retour de test (concert Jitterbug Riot) : la séquence multicam ne contenait qu'une caméra, et monter un concert entier aux touches 1 à 9 est long. Maintenant CutDeck monte tout seul ; tu choisis seulement combien de changements de plan tu veux.

## Montage automatique
- À la création (Séquence › Créer une séquence multicam…) : **Montage automatique** : Un seul angle, **Posé** (plans de 6 à 12 s), **Normal** (3 à 7 s) ou **Dynamique** (1,5 à 4 s), **selon** : Automatique, Musique ou Parole.
- Sur une séquence multicam déjà créée : Séquence › **Montage multicam automatique…** ; **Autre version** donne d'autres choix avec les mêmes réglages. L'analyse est faite une fois : changer de rythme ou de version est immédiat. Un Ctrl+Z à chaque fois.
- **Musique** (concert, clip) : les changements tombent sur les temps, de préférence sur le premier temps d'une mesure ; plans plus courts quand la musique est forte, plus longs dans les passages calmes ; plutôt des plans serrés dans les passages forts et un plan large au début d'une nouvelle partie.
- **Parole** (interview, podcast) : la caméra de celui qui parle (son micro l'entend plus fort que d'habitude), un plan de coupe plus court (plan large) entre deux, les coupes dans les pauses (jamais au milieu d'un mot), un plan large quand les échanges vont vite. Si les micros ne permettent pas de savoir qui parle (une seule personne), CutDeck alterne pendant les pauses.
- **Automatique** : CutDeck écoute le son principal : beaucoup de pauses = parole, sinon musique.
- Toujours : jamais deux fois le même angle d'affilée, les caméras peu utilisées reviennent, une caméra floue, noire ou trop bougée est évitée, jamais de plan minuscule quand une caméra démarre un peu plus tard. Tu retouches ensuite avec les touches 1 à 9 ou la vue des angles.

## Corrections
- Touches 1 à 9 au tout début : « ne filme pas tout ce plan » quand la caméra démarrait un peu après (0,7 s sur le concert). Le changement se fait maintenant là où la caméra commence à filmer.
- Calage d'une musique : la « confiance » était basse (1,7 à 2,2) alors que le calage était juste, parce que la musique se répète à chaque mesure. Chaque tiers du fichier est maintenant recalé à part : s'ils tombent au même endroit, le calage est marqué sûr.

## Claude
- `auto_multicam` (rythme posé / normal / dynamique, musique / parole / auto, variant pour une autre version) ; `create_multicam` accepte `rhythm` pour monter dès la création.

Testé sur le concert (3 caméras + mixage) : 27 plans en posé, 44 en normal, 88 en dynamique, coupes sur les temps, les 3 caméras utilisées à parts égales ; sur l'interview (2 caméras) : détectée comme parole, une seule personne, coupes dans les pauses.

Après installation : relancer INSTALLER_CLAUDE.bat, redémarrer Claude Desktop et ouvrir une nouvelle conversation (nouvel outil).
