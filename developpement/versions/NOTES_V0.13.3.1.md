# CutDeck V0.13.3.1 — Correctifs : effets du clip, couleur automatique

Correctifs ajoutés à la V0.13.3 (qui parle ?). Contient aussi les V0.13.0 à V0.13.3, pas encore testées.

**« Effets du clip : Aucun effet » alors que le clip a des effets**
- Les effets combinés comme Punch-in ou Moment de vérité posent des zooms et des mouvements, pas des effets de la liste : la rubrique affichait donc « Aucun effet ».
- Maintenant « Effets du clip » montre **les effets combinés posés** (par exemple « Effets combinés posés : Punch-in, Moment de vérité »), et **chaque animation** (Zoom animé · 8 points, Déplacement animé, Rotation animée, Volume animé, Opacité animée).
- Chaque animation a un bouton **« Retirer »** (un seul Ctrl+Z).

**Couleur › Automatique : rien ne semblait changer**
- L'ancienne analyse proposait des réglages très prudents, ensuite divisés par deux (intensité 50 %). Sur ton image, cela donnait un contraste de +3 % à peine : invisible.
- Maintenant CutDeck **simule exactement son propre filtre de couleur** sur cinq images du clip. Il cherche les réglages qui donnent vraiment des noirs profonds (~4 %), des blancs nets (~95 %), des tons moyens entre 40 et 52 %, et des gris neutres.
- La balance des blancs ne se fie qu'aux vrais gris (murs…). Un grand vêtement pâle, comme ton sweat vert d'eau, n'est plus pris pour du gris. Elle reste modérée : la moitié de la dominante est retirée.
- Les couleurs ternes sont un peu ravivées (vibrance), les couleurs criardes calmées.
- Intensité par défaut : **80 %** (au lieu de 50 %).
- Sur une image de ton vlog (ta capture d’écran), à 80 % : noirs de 6,4 % → 5 %, blancs de 87 % → 95 %, contraste +13 %, vibrance +16 %. Mesuré sur le vrai rendu.

765 tests réussis ; banc de parité lecteur/export : 67 scènes sur 67 conformes.
