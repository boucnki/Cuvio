# CutDeck V0.19.2 — Montage multicam : une vraie logique de montage

Retour de test de la V0.19.1 (concert en Dynamique) : « trop de passages sur le plan du batteur, un plan fixe qui ne bouge pas beaucoup ; si sur une caméra il ne se passe pas grand-chose, je la montre, mais pas tout le temps ; là on dirait une rotation entre les plans ». Le mode Normal et l'interview étaient bons.

## Ce qui change (musique)
- CutDeck donne maintenant un **rôle** à chaque caméra, comme un monteur :
  - **caméra principale** : celle où il se passe le plus de choses (cadreur qui suit l'action, mouvement, visages). Elle est montrée le plus (environ 70 % du temps sur le concert) et ses plans sont plus longs ;
  - **plan large** : la caméra aux plus petits visages ; pour situer la scène, au tout début et au début de chaque nouvelle partie de la musique, plus souvent dans les passages calmes ;
  - **plans de coupe** : les caméras fixes où il se passe peu de choses (le batteur) ; montrées de temps en temps, en plans courts, puis on revient à la principale. Jamais deux plans de coupe d'affilée.
- Le temps d'écran suit la pertinence : une caméra deux fois moins vivante est montrée beaucoup moins souvent (environ 15 % du temps pour le batteur au lieu de 33 %).
- Deux caméras aussi vivantes l'une que l'autre se partagent l'écran.
- Montage multicam automatique… : nouveau choix **Caméra principale** (Automatique ou une caméra précise). Le message de fin dit les rôles trouvés.
- Claude : `auto_multicam` accepte `main_angle` et rend les rôles.

Sur le concert de test (3 caméras) : JBR_04 principale (67 % du temps), JBR_01 plan large (15 %), JBR_07 batteur en plan de coupe (17 %, 18 plans sur 77 en Dynamique, plus courts).

L'interview (parole) ne change pas.

Après installation : relancer INSTALLER_CLAUDE.bat, redémarrer Claude Desktop et ouvrir une nouvelle conversation.
