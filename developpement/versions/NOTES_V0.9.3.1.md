# CutDeck V0.9.3.1 — Correctif lecture après la découpe des silences

**La lecture redémarre après une découpe des silences**
- Avec des centaines de clips tirés d'une vidéo 4K, CutDeck fabriquait en même temps une vignette par clip : deux décodages 4K à la fois, pendant plusieurs minutes. Avec la création du proxy en plus, il ne restait plus assez de ressources pour la lecture.
- Les vignettes se font maintenant une par une, en arrière-plan à basse priorité, et se mettent en pause dès qu'on appuie sur Lecture. La forme d'onde passe aussi en basse priorité.
- Le montage découpé est lu par beaucoup moins de chaînes de traitement : les coupes de la découpe des silences avaient des arrondis d'1 µs qui empêchaient de les regrouper.
  - 1re image : environ 0,6 s au lieu de 2,4 s, mesuré sur ton montage reconstruit (412 clips).
  - Son : 0,5 s au lieu de 3 s.

**Dézoom de la timeline**
- Le dézoom maximal montre maintenant tout le montage, quelle que soit sa durée. Avant, on ne voyait qu'environ 11 min d'un montage de 26 min.
- Le curseur de zoom est progressif : il va de « tout le montage » à 320 px/s.

**Diagnostic**
- La mémoire utilisée s'affiche enfin sous Windows dans MESURES-LECTURE.txt (elle indiquait « ? »).
- Une lecture interrompue par Pause ou par un saut n'apparaît plus comme une erreur.
