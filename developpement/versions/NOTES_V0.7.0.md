# CutDeck V0.7.0 — stabilisation vidéo

## Nouveau
- **Stabilisation** (panneau Outils IA du clip ▸ Stabilisation) : sélectionne un clip vidéo,
  choisis la force, clique « Stabiliser le clip ».
  - **Douce** : enlève les tremblements et garde les mouvements voulus (panoramiques,
    marche). Zoom automatique de 8 % au maximum.
  - **Forte** : image beaucoup plus posée. Zoom automatique de 15 % au maximum.
  - CutDeck analyse le mouvement de la caméra une seule fois (avec la carte graphique si
    possible). Le résultat est gardé en cache : changer de force ensuite est immédiat.
  - Les tremblements et les petites rotations sont corrigés. Un léger zoom fixe cache les
    bords, sans bandes noires. Le pourcentage de zoom est affiché.
  - **Avant / après** : la case « Voir l'original (avant) dans le lecteur » montre le clip
    sans stabilisation, dans le lecteur seulement (l'export reste stabilisé).
  - « Retirer la stabilisation », Ctrl+Z, sauvegarde dans le projet. Un clip coupé en deux
    garde sa stabilisation sur les deux morceaux.
  - Le lecteur et l'export utilisent exactement les mêmes corrections.

## Corrigé
- Dézoom vertical de la timeline : les clips ne se décalent plus face aux noms de pistes
  (ex. une vidéo qui semblait sur la piste des sous-titres).

## Limites connues
- Pendant une transition, la partie rendue par la transition n'est pas encore stabilisée.
- Une vidéo qui ne tremble presque pas : CutDeck le signale, la stabilisation change peu.

## Diagnostic
Nouveaux événements : `stabilization_requested`, `stabilization_analysis_start`,
`stabilization_analysis_complete`, `stabilization_ready`, `stabilization_changed`,
`stabilization_compare`, `stabilization_failed`.

Validation : 376 tests réussis, dont un essai réel (vidéo secouée → tremblements divisés
par plus de 5 à l'export, lecteur identique) et l'alignement pistes/en-têtes au dézoom.
