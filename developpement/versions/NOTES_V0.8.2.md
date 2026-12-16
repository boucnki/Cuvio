# CutDeck V0.8.2 — recadrage 9:16 qui suit le visage

## Nouveau
Dans la fenêtre d'export, option **« Si la forme change » → « Recadrer en suivant le visage »**
(à côté de Bandes noires, Fond flou, Recadrer au centre). Ton projet reste en 16:9 ;
à l'export en 9:16 (preset TikTok / Reels / Shorts, ou autre forme), le cadre vertical
suit la personne.

## Comment ça suit
- La **personne principale** est suivie ; si elle n'est pas dans le plan, le plus gros
  visage fiable. Même détection que le flou (les analyses déjà faites sont réutilisées ;
  sinon CutDeck analyse les clips au moment de l'export).
- **Changement de plan** : le cadre saute net vers le nouveau visage, il ne glisse pas.
- **Dans un plan** : le cadre reste calme et glisse doucement quand la personne bouge
  (pas de tremblement).
- **Aucun visage** : le cadre garde sa dernière position, ou le centre.
- Si l'analyse échoue, l'export continue avec « Recadrer au centre » (rien n'est bloqué).

## Mesuré sur « suivivisage » (39 s, 2 personnes, plusieurs plans)
Le visage est dans la zone centrale du cadre (25–75 %) dans 89 % des images contrôlées ;
sans suivi, la personne sortait souvent du cadre vertical.

## Limites connues
- Le suivi est calculé sur l'image du clip : zoom/position/keyframes du clip ne sont pas pris en compte.
- Export uniquement (pas dans l'aperçu).

## Prochaine étape
V0.8.3 : suivi de sujet (rectangle dessiné dans le lecteur ; texte ou image collé qui suit).
