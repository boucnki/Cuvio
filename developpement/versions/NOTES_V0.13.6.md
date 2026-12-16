# CutDeck V0.13.6 — Clôture de la V0.13 (voix et parole)

Dernière version de la V0.13 : sous-titres mieux découpés, transcription relue, voix propre vérifiable, et le rectangle de l'onglet Médias corrigé.

**Onglet Médias : le rectangle rouge**
- Après avoir glissé un média vers la timeline, la liste croyait le bouton de la souris encore enfoncé. Elle dessinait alors un rectangle de sélection qui suivait la souris.
- Ce rectangle disparaît maintenant à la fin du glisser, et dès qu'on bouge la souris sans bouton enfoncé. La sélection est gardée.

**Voix propre : savoir si elle marche**
- « Écouter sans la voix propre » : le lecteur rejoue la voix d'origine. Lance la lecture et alterne pour entendre la différence. L'export n'est pas touché.
- « Analyser » mesure aussi l'effet sur la première minute : bruit de fond avant et après, niveau de la voix, et écart voix / bruit (plus il est grand, plus la voix ressort).
- Un exemple est fourni : `exemples/voix-a-nettoyer.wav`, une voix enregistrée « mal » exprès, avec souffle, ronflement à 50 Hz et écho. Avec la voix propre, le bruit de fond baisse de 7 dB et l'écart voix / bruit passe de 4 à 12 dB.
- « Égaliser le volume » peut enfin monter une voix faible : ta voix à −33 LUFS restait bloquée à +6 dB. Avec la voix propre active, le gain passe dans sa chaîne, avant le compresseur et le limiteur, jusqu'à +24 dB, sans saturer.

**Sous-titres découpés au sens**
- Un sous-titre ne finit plus sur « la, de, le, pour… » ni sur « et, mais, qui ». Il coupe de préférence en fin de phrase, après une virgule et dans les pauses. Par exemple, plus de « c'est quoi la / santé mentale ? ».
- Le mode automatique (« Auto (phrases) ») est réécrit : chaque coupe est choisie parmi toutes les possibles.
- Deux lignes équilibrées, coupées entre deux groupes de sens : « Mais est-ce que tu savais / que la santé mentale, » au lieu de « … que la santé / mentale, ».
- Temps de lecture : un sous-titre reste un peu dans le silence qui suit, jusqu'à 17 caractères par seconde et au moins 1 s en mode automatique. Il ne chevauche jamais le suivant.
- Mesuré sur ton vlog « santé mentale », pour les modes Auto, 5 mots et 3 mots :

  | Mode | Fins sur « la / de… » avant | après |
  |---|---|---|
  | Auto, 1 ligne | 21 | 0 |
  | Auto, 2 lignes | 7 | 0 |
  | 5 mots | 7 | 0 |
  | 3 mots | 38 | 11 |

  En mode Auto 2 lignes, les retours à la ligne mal placés passent de 22 à 0.

**Transcription**
- Relecture automatique du français : majuscules accentuées (« À l'inverse », « Ça », « Écoute », « Être »…) et phrases répétées en boucle retirées.
- « Précis » est choisi par défaut sur un PC avec une carte NVIDIA, et ton choix est retenu.
- Onglet Texte, « À vérifier (n) ▸ » : va au prochain sous-titre qui contient un mot dont Whisper n'était pas sûr. La ligne porte un ⚠ et l'infobulle donne les mots. « Appliquer » le valide.
- Export .srt : si les personnes sont reconnues, CutDeck propose d'écrire « Loulou : … » devant leurs sous-titres.

Tous les tests réussissent ; banc de parité lecteur/export : 67 scènes sur 67 conformes.
