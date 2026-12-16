# CutDeck V0.4.9.10 — les sous-titres suivent le montage

## Nouveau : sous-titres liés aux clips
Chaque sous-titre suit **le clip dont il transcrit le son**. Quand tu modifies le montage
après la transcription, les sous-titres restent sur les bons mots :

| Action sur le clip | Sous-titres |
|---|---|
| **Déplacer** (ou décaler à l’image) | ils bougent avec le clip |
| **Couper** | rien ne change, même pour un sous-titre à cheval sur la coupe |
| **Rogner le début / la fin** | les mots coupés disparaissent du sous-titre ; un sous-titre entièrement coupé est supprimé |
| **Supprimer** | les sous-titres du clip sont supprimés |
| **Supprimer avec raccordement**, fermer un espace | les sous-titres suivants reculent avec leurs clips |
| **Vitesse** | les temps des sous-titres et des mots suivent la vitesse |
| Sous-titres hors de tout clip (fin, trou) | inchangés |

- Tout se fait **dans la même étape d'annulation** que l'action sur le clip (Ctrl+Z annule
  les deux).
- Les minutages mot à mot (animations, mot clé) restent justes : vérifié sur 300 montages au
  hasard (≈ 1 800 actions, 10 000 mots) — chaque mot reste sur son son.
- Si la piste de sous-titres est **verrouillée**, elle ne bouge pas.
- Le message « le montage a changé depuis la transcription » n'apparaît plus après ces
  actions : les sous-titres sont toujours à jour.
- Rapide : 3 000 sous-titres et 500 clips remis en place en 0,1 s.
- Diagnostic : événement « subtitles_followed_edit » (déplacés / raccourcis / supprimés).

## Corrigé
- **Grossit décoché** : le mot clé revient maintenant à la taille normale du texte (il
  restait gros). Le recocher lui redonne la taille du style (200 % pour Podcast) ou celle
  que tu avais réglée.

## À tester sous Windows
1. Transcrire une vidéo, puis : couper un clip au milieu d'une phrase, déplacer la 2ᵉ
   partie, rogner un début, supprimer un clip, changer une vitesse → les sous-titres
   suivent ; Ctrl+Z remet tout.
2. Décocher / recocher « Grossit ».

Validation : 334 tests réussis + recettes (dont la nouvelle recette de montage).
