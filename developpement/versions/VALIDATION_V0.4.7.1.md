# Validation CutDeck V0.4.7.1

## Pack essentiel

- Entrée : Fade In, Slide In, Zoom In, Pop, Rise & Settle et Reveal ;
- Sortie : Fade Out, Slide Out, Zoom Out et Wipe Out ;
- Accent : Pulse et Breathing.

Les déplacements acceptent gauche, droite, haut et bas. Reveal et Wipe Out
acceptent gauche ou droite. Les valeurs par défaut restent modérées et chaque
durée se règle en images depuis les deux interfaces de titre.

## Garde-fous

- une recette est une contribution relative : elle n’efface ni valeur statique
  ni keyframe manuelle ;
- une seule recette est stockée par catégorie et son remplacement reste
  annulable ;
- les plages Entrée/Accent/Sortie ne se chevauchent pas, y compris sur un titre
  de trois images ;
- Breathing occupe la zone centrale disponible sans empiéter sur l’Entrée ou la
  Sortie ;
- le lecteur compose la texture native pleine qualité, sans cuire le texte dans
  l’aperçu vidéo 480×270 ;
- l’export utilise les mêmes progressions en images ;
- les fondus usuels utilisent des commandes alpha limitées aux images animées,
  afin d’éviter un `geq` par pixel sur tout le titre ;
- le cache de texture anticipe le léger dépassement de Pop/Pulse/Breathing pour
  conserver la netteté.

## Validation automatisée

- 50 tests Python : 47 réussis et 3 GUI ignorés sans PySide6 ;
- les douze graphes ont été exécutés par FFmpeg sur 25 images chacun ;
- les dix transitions stables restent validées ;
- le présentateur audio/vidéo reste validé à 24/25/30/50/60, 29,97 et
  59,94 i/s ;
- DLL Windows x64 reconstruite avec l’identité
  `cutdeck-text-renderer-0.4.7.1-abi1-zig-x64`.

Le contrôle visuel Windows doit vérifier en priorité la synchronisation exacte
du lecteur et de l’export, les quatre directions de Slide et le comportement
des titres extrêmement courts.
