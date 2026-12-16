# Validation CutDeck V0.4.7.5

## Portée

- catalogue porté de 10 à 23 styles intégrés, sans modifier le schéma projet ;
- déplacement horizontal des clips texte depuis la timeline avec aimantation,
  collisions contrôlées et historique commun ;
- onglet Effets contextuel : animations du titre ou transitions vidéo selon la
  sélection ; l’onglet Texte reste disponible pour la mise en forme complète ;
- politique audio Windows stéréo prioritaire avec repli mono puis natif.

## Contrats vérifiés

- les styles intégrés ont des identifiants uniques et produisent tous un
  `TitleStyle` normalisé ;
- déplacer un titre conserve texte, style, keyframes et composition
  Entrée/Accent/Sortie ;
- un simple clic sur un titre ne crée pas de déplacement dans l’historique ;
- le bord droit modifie toujours uniquement la durée ;
- une sortie préférée 96 kHz / 8 canaux ne passe qu’après toutes les solutions
  PCM stéréo ou mono usuelles ;
- compilation Python complète et suite métier exécutée sous Linux.

## Validation Windows requise

La carte son et l’interface Qt Multimedia Windows ne sont pas présentes dans
l’environnement de construction. Après installation, vérifier un MP4 avec son
sur 30 secondes, puis une sélection alternée titre/vidéo et le déplacement de
deux titres adjacents. Le journal `cutdeck.log` indique le format PCM retenu.
