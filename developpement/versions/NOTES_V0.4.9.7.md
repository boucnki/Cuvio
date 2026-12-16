# CutDeck V0.4.9.7 — sous-titres plus fluides + choix du mot clé

Retours sur la 0.4.9.6 : Podcast « bugé » quand les sous-titres s'enchaînent (certains
passent trop vite), Bubble et Dégradé karaoké qui font un peu laguer l'image.

## Sous-titres qui s'enchaînent (Podcast, Minimal, Documentaire…)
- Quand un sous-titre suit directement le précédent, CutDeck **ne fait plus le fondu de
  sortie puis le fondu d'entrée** : le texte est remplacé directement. Avant, le texte
  clignotait entre deux sous-titres et un sous-titre court n'était presque jamais à 100 %.
  Le fondu reste au début et à la fin d'une suite de sous-titres.
- **Plus de sous-titres « éclair »** : quand Whisper donne 3 mots en 0,2 s (cas de ta
  vidéo : « je vais faire »), le découpage choisit d'autres coupures, et un sous-titre
  encore trop court peut commencer jusqu'à 0,2 s plus tôt, dans le silence qui le précède.
  Sur ta vidéo, en 4 mots : le plus court passe de **0,20 s à 0,54 s**.
  ⚠ Pour en profiter sur un projet existant : re-transcrire, ou changer « Mots par
  sous-titre » (ou ré-appliquer le style après avoir choisi un autre nombre de mots).

## Fluidité du lecteur
- Les images de sous-titres sont **réduites à la taille du lecteur** avant l'affichage :
  en vertical 4K, une image de 2 000 px était redimensionnée à chaque image vidéo ; elle
  en fait maintenant ≈ 500. L'export garde la pleine résolution.
- Le lecteur prépare **24 états à l'avance** (au lieu de 10) et garde les plus proches.
- La préparation en arrière-plan **laisse la main à la vidéo** entre deux rendus pendant
  la lecture.
- Images de sous-titres **≈ 30 % plus rapides à écrire et ≈ 45 % plus rapides à lire**
  (compression PNG plus légère, uniquement pour les sous-titres).
- **Podcast et Hormozi** : la croissance du mot clé est maintenant dessinée en agrandissant
  l'image du mot (au lieu de refaire le rendu de toute la ligne à chaque étape) :
  ≈ 40 % de temps de rendu en moins pour Podcast. Le mot grossit posé sur sa ligne.

## Nouveau : choisir le mot clé
Dans **Sous-titre sélectionné**, à côté de Début / Fin : liste **Mot clé**.
- **Automatique (…)** : CutDeck choisit (le mot proposé est affiché entre parenthèses) ;
- ou n'importe quel mot du sous-titre : il devient le mot clé (grossi, coloré, surligné…
  selon le style). C'est enregistré tout de suite et annulable (Ctrl+Z).
(Équivalent à écrire le mot entre étoiles `*mot*`, qui marche toujours.)

## À tester sous Windows
1. Re-transcrire la vidéo de test avec **Podcast** : enchaînements sans clignotement,
   plus de sous-titre trop rapide.
2. **Bubble** et **Dégradé karaoké** : lecture plus fluide (diagnostic « Fluidité »).
3. Choisir un autre mot clé dans la liste et vérifier le rendu.

Validation : 308 tests réussis (6 nouveaux).
