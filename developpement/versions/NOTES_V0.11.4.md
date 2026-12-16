# CutDeck V0.11.4 — Retours du gros test

**Ce que montrait ton diagnostic** (vlog 4K de 1 h 20) :
- La lecture 4K passait bien par ta carte NVIDIA, à 24,4 images/s sur 25, sans proxy.
- Le proxy d'1 h 20 occupait la carte pendant tout le test (environ 10 % en 9 min).
- Le rendu d'aperçu ne démarrait jamais, parce qu'il attendait la fin du proxy.
- Une image à l'arrêt mettait 2 à 24 s : elle était décodée en 4K par le processeur.

## Ce qui change
- **Plus de proxy quand la carte lit déjà la vidéo.** Si la carte graphique lit et réduit l'original (comme chez toi), CutDeck ne fabrique plus de proxy : la barre « Préparation lecture fluide » disparaît pour ces vidéos. Les proxys restent pour les vidéos que la carte ne sait pas lire : vidéos de téléphone tournées, HDR, AV1. Si la carte échoue, les proxys reviennent automatiquement.
- **Message de chargement.** Il n'apparaît plus qu'après 0,8 s d'attente, et sans l'avertissement « la vidéo peut saccader ».
- **Images à l'arrêt** : un original 4K est maintenant décodé et réduit par la carte, comme à la lecture, au lieu de l'être par le processeur. Si la carte refuse, nouvel essai par le processeur.
- **Rendu d'aperçu** : il ne dépend plus des proxys, donc il démarre même pendant leur préparation quand la carte lit les originaux. Un morceau déjà rendu reste valable quand le proxy arrive.

## Effets
- **« Tout le clip »** : nouvelle case sous les réglages des effets combinés. Cochée, l'effet couvre toute la durée du clip sélectionné ; par exemple, un Zoom progressif du début à la fin du clip.
- **Noir et blanc** : nouveau bouton dans la famille Ambiance, qui met tout le clip en noir et blanc. L'effet réglable de 0 à 100 % existait déjà, dans « + Ajouter un effet » › Looks › Noir et blanc.

## Inverser
- **Clip long** : au-delà de 30 s, CutDeck prévient avant de commencer. En 4K, inverser prend à peu près la durée du clip ; le conseil est de couper d'abord le passage voulu.
- **Arrêter** : cliquer de nouveau sur Inverser pendant la préparation propose de l'arrêter.
- **Temps restant** : il s'affiche dans la barre d'état (« … 34 % — encore ~2 min »).
- **Vitesse** :
  - deux morceaux sont traités en même temps (l'un est décodé pendant que l'autre est encodé) ;
  - en 4K, morceaux d'1 s pour limiter la mémoire ;
  - sans carte, l'encodage processeur est 2,3 fois plus rapide.
- **Diagnostic** : la durée de chaque inversion y est notée.

## Vérifications
- 632 tests réussis.
- Banc de parité : 61/61.
