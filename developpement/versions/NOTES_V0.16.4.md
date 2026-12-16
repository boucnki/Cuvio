# CutDeck V0.16.4 — Zooms raisonnables, paroles au bon moment

Notes de la V0.16.3 : `developpement/versions/NOTES_V0.16.3.md`.

Ton export de MM3 : **5 min 46 pour 3 min 30** (avant : 35 min), sans aucune reprise ni erreur.

## Zooms trop forts

Ta séquence était en **paysage** (3840×2160) parce qu'elle prenait le format du **premier** rush du montage, alors que la plupart de tes rushs sont **verticaux**. Pour « remplir l'image », 101 plans verticaux étaient agrandis à **316 %** (354 % avec le zoom punch).
- Le format du montage est maintenant celui de la **majorité** des plans (en durée).
- Un rush **dans l'autre sens** (vertical dans un montage horizontal, ou l'inverse) n'est plus agrandi : il est montré **entier sur un fond flou** de lui-même.
- Un rush d'un format proche (4:3 dans du 16:9…) est recadré au plus à 1,6×, centré sur le visage.
- Même règle pour « Autre moment / Autre rush » au clic droit.
- La case s'appelle maintenant « Sans bandes noires (rushs d'un autre format) ».

## Paroles décalées

Ton diagnostic : là où les lignes étaient reconnues, elles étaient justes à ±50 ms. Mais entre 1:10 et 1:40, un refrain a été rapproché de la **mauvaise répétition**, et une vingtaine de lignes se sont tassées entre 1:19 et 1:23 : on voyait les paroles suivantes avant qu'elles soient chantées. En plus, Whisper avait pris ta chanson pour du **norvégien**.
- Nouveau calage : d'abord le décalage global entre la fiche en ligne et ta version, puis **chaque ligne cherchée seulement près de sa date** (±2,5 s). Un refrain ne peut plus être pris pour un autre.
- Les mots presque bien entendus comptent (« vitait » pour « vivait »).
- Les lignes restent **exactement où elles sont chantées** (plus de déplacement vers un temps : il pouvait les faire apparaître en avance).
- La langue de l'écoute est déduite des paroles (français ici).
- Vérifié sur ce que Whisper a entendu chez toi : les 46 lignes repérables retrouvées à leur instant, que la fiche soit décalée de 0, +7, −4 ou +13 s.

---

## À tester

1. Refaire le montage musique avec les mêmes rushs : le montage doit être **vertical**, les rushs horizontaux entiers sur fond flou, plus de zooms énormes.
2. Sous-titres › Paroles de la musique… : chaque ligne doit apparaître quand elle est chantée, refrains compris.
3. Envoie le diagnostic complet après (menu Diagnostic).
