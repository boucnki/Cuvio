# CutDeck V0.19.3 — Multicam prêt pour 8 caméras

Demandes de Clément après la V0.19.2 : choisir le son principal (ou le laisser en automatique) ; « blinder » le multicam avant l'essai à 8 caméras ; un montage automatique, fluide et cohérent avec ce qui se passe dans les vidéos, pas des caméras à parts égales.

## Son principal
- Créer une séquence multicam : liste **Son principal** bien visible (avant, des boutons ronds dans la dernière colonne, souvent hors de vue). **Automatique** : un son à part (micro, table de mixage) qui couvre la scène, sinon le son le plus net des caméras (CutDeck mesure le bruit de fond, la dynamique et la saturation de chaque son pendant le calage).
- Montage multicam automatique… : on peut aussi **changer le son principal** d'une séquence déjà créée (calé comme les caméras, un Ctrl+Z). Le son conseillé est indiqué.

## Un montage qui suit les vidéos
- Pour chaque caméra, CutDeck sait **ce qu'il y a à voir à chaque instant** (mouvement dans l'image, visages, passages flous, noirs, bougés ou masqués).
- À chaque coupe, il choisit la caméra où il se passe quelque chose **maintenant** : un batteur peu montré d'habitude passe à l'écran pendant son solo ; une caméra qui fait un mouvement brusque est quittée avant et on n'y revient qu'après.
- Il **coupe sur l'action** : sur un temps de la musique, de préférence au moment où une autre caméra devient intéressante ou où l'image actuelle s'éteint.
- Rôles : **plusieurs caméras principales** (à 8 caméras, les cadreurs qui suivent les musiciens), **plusieurs plans larges** (face, côté, fond de salle), les caméras fixes en plans de coupe. Le temps d'écran suit la pertinence de chaque caméra, pas des parts égales.
- Grammaire du montage : pas deux plans qui se ressemblent à la suite (deux plans larges presque identiques), pas d'aller-retour entre deux caméras quand il y en a d'autres, pas deux plans de coupe d'affilée, plan large au début d'une partie de la musique.

Sur les 8 caméras du concert (copies réduites) : les 3 caméras à la main font ~72 % du temps, les 3 plans larges, le guitariste et le batteur se partagent le reste ; les 8 caméras sont utilisées, à 2,5 s par plan en Dynamique.

## Solidité et fluidité
- Calage : une caméra qui n'entend pas assez la référence (au fond de la salle, ou qui ne filme qu'une partie) est recalée sur une autre caméra déjà sûre (« calé sur … ») ; une caméra qui ne filme qu'en partie avec la référence n'est plus jugée douteuse à tort ; une heure à 8 caméras ne garde plus tout le son en mémoire.
- Analyse des caméras **en parallèle** (plusieurs à la fois), montage calculé hors de l'interface.
- Vue des angles : 8 caméras sur deux rangées de 4, vignettes chargées en parallèle.
- Timeline : plus de gel d'une demi-seconde à chaque vignette avec beaucoup de plans (séquence multicam de 90 plans) ; forme d'onde dessinée seulement pour la partie visible.

## Claude
- `auto_multicam` : `audio_media_id` pour changer le son principal ; `create_multicam` choisit le son le plus net si on ne précise rien.

Après installation : relancer INSTALLER_CLAUDE.bat, redémarrer Claude Desktop et ouvrir une nouvelle conversation.
