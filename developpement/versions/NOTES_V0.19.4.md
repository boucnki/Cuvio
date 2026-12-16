# CutDeck V0.19.4 — Le montage multicam ne garde que ce qui s'entend

Retour de Clément après l'essai à 8 caméras : « ça me paraît bien » (concert, Normal et Dynamique). Analyse des deux montages et du diagnostic : 8 caméras utilisées, caméras principales ≈ 70 % du temps, plans larges au début et sur les parties, aucune erreur au journal.

## Ce qui n'allait pas
- Le son du concert ne commence qu'à ~18 s et s'arrête à ~205 s, alors que la séquence durait 227 s : **près de 40 s sans musique** (intro vide, puis le batteur seul sur la fin, pendant que les autres caméras avaient fini).

## Ce qui change
- Le montage automatique **retire le silence au début et à la fin** : il repère la partie où le son principal se fait entendre (avec 1 s d'air avant, 2 s après) et raccourcit la séquence à cette partie ; caméras et son restent calés. Le montage démarre sur un plan large au début de la musique.
- Case **« Retirer le silence au début et à la fin »** dans Montage multicam automatique… (cochée par défaut ; décochée = toute la séquence). Message d'état : « Retiré : 18 s sans son au début et 20 s sans son à la fin ». Une seule étape d'annulation.
- Rien n'est retiré si le son couvre presque toute la séquence, si le gain est de moins de 6 s, ou si la séquence contient autre chose que les plans et le son multicam (titres, etc.).
- Claude : `auto_multicam` a `trim_silence` (vrai par défaut).

## Pas touché (volontairement)
- Rythme, rôles des caméras et choix des plans : les deux vidéos montrent un montage cohérent (gros plans de la chanteuse sur les refrains, batteur sur ses passages, plan large pour situer). Dynamique : plans de 1,65 s en médiane (4 temps à 148 bpm).

## À savoir
- Lecture à 8 caméras en 1080p : quelques saccades au premier passage (proxys en cours de création) ; à surveiller, pas encore traité.
