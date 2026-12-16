# CutDeck V0.16.1 — Les paroles de la musique en sous-titres, sur les temps

Notes de la V0.16.0 : `developpement/versions/NOTES_V0.16.0.md`. Les V0.15.2, V0.15.3 et V0.16.0 n'ont pas encore été testées sur ton PC : ce ZIP les contient, tout est à tester ici.

## Paroles de la musique

- **Sous-titres › Paroles de la musique en sous-titres…** (ou Ctrl+K « paroles ») : CutDeck écoute **seulement la musique** de la séquence (pas la voix des rushs), écrit les paroles avec Whisper et les pose en sous-titres.
- **Dans le rythme** : chaque phrase apparaît sur un temps de la musique et s'efface sur un temps ; les mots gardent leur écart d'origine (utile pour l'effet mot par mot). Un décalage maximal de 0,25 s (le chant est daté à ~0,1-0,3 s près par Whisper) ; une phrase trop loin d'un temps garde sa place. Les temps viennent du montage sur la musique si tu en as fait un, sinon ils sont analysés à ce moment.
- **Dans « Nouveau montage sur la musique »** : case « Paroles en sous-titres » (décochée par défaut) : après la création de la séquence, les paroles sont écrites toutes seules.
- Choix de la langue de la chanson (ou détection automatique) ; la qualité suit le réglage « Rapide / Précis » de la fenêtre Sous-titres (**Précis = meilleur pour les paroles**, mais plus long).
- Le texte est incrusté dans la vidéo, sur une ligne ; modifiable ensuite comme tous les sous-titres (style, mots, position). Un seul Ctrl+Z.
- **Attention** : Whisper se trompe plus sur un chant que sur une voix parlée (musique forte, voix mixée, mots étirés, langues rares). Relis les paroles dans l'éditeur de sous-titres. Pas de séparation de la voix dans cette version.

---

## À tester

1. Séquence avec une chanson : Sous-titres › Paroles de la musique… : durée, qualité des mots (Rapide puis Précis), mots tombant sur les bons temps.
2. Nouveau montage sur la musique avec la case « Paroles en sous-titres ».
3. Le reste (V0.15.2 → V0.16.0) : démarrage, export 4K, flashs/fondus, ralentis, titres, couleurs, musique sous la voix, meilleurs moments d'après la parole.

Envoie le diagnostic complet après le test (menu Diagnostic).
