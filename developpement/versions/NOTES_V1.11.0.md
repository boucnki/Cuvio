# Cuvio V1.11.0 — sous-titres sans ponctuation, plusieurs personnes

## Ponctuation à l'image
- **Sans virgules ni points** existait déjà (en haut de la fenêtre Sous-titres, à côté de
  « Incruster ») : virgules, points, points-virgules, deux-points et « … » disparaissent à
  l'image, le texte édité et le fichier SRT les gardent.
- Nouveau, juste à côté : **ni « ? » ni « ! »** pour n'avoir **aucune ponctuation** du
  tout, y compris les « ? » et « ! » isolés à la française (« Tu viens ? »).

## Plusieurs personnes
- **Changements de personne au mot près** : la reconnaissance de qui parle regroupait les
  mots en morceaux de 2 s ; un « Oui ! » glissé au milieu de la phrase de quelqu'un d'autre
  lui était attribué. Chaque mot est maintenant réécouté seul (0,8 s autour de lui) quand
  il y a au moins deux voix. Mesuré sur un dialogue reconstitué : 69 mots bien attribués
  sur 72, contre 64.
- **Dialogues à tirets** (case cochée par défaut, à côté de « Reconnaître qui parle ») :
  deux répliques rapides de deux personnes (8 mots au plus chacune, moins de 0,6 s
  d'écart) partagent un sous-titre, une ligne chacune, comme à la télévision :
  « – Tu viens ? / – J'arrive. ». La réplique courte ne disparaît plus en 0,4 s, et le mot
  à mot reste possible. Appliqué à chaque reconnaissance de qui parle (un Ctrl+Z).
- **Voix vraiment superposées** : la transcription n'écrit que la voix la plus forte.
  Essayé : l'empreinte de voix d'un mélange ressemble seulement à la voix dominante, elle
  ne permet pas de repérer la seconde. Il faudrait un modèle de séparation des voix,
  à étudier pour une prochaine version.
