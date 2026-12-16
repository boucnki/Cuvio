# Validation CutDeck V0.4.8.2 — intégration complète des sous-titres

## Livré

- piste **ST Sous-titres** dédiée, toujours placée au-dessus des pistes vidéo ;
- segments sélectionnables, déplaçables dans le temps et redimensionnables par
  le bord droit ;
- inspecteur contextuel : texte, début, fin, position verticale, visibilité,
  activation graphique et verrouillage ;
- sélection dans le lecteur, glisser vertical et double-clic vers l’éditeur
  complet ;
- visibilité et verrouillage disponibles dans les contrôles de piste et dans
  la fenêtre Sous-titres ;
- suppression, timecodes, texte et réglages de piste reliés à l’historique
  commun annuler/rétablir ;
- protection contre le dépôt ou le déplacement d’un média sur la piste ST ;
- conservation du rendu natif et du cache unique de la V0.4.8.1.

## Contrôles automatisés

- compilation AST et bytecode des six modules modifiés ;
- sérialisation de la visibilité, du verrouillage et de la position verticale ;
- identité stable des segments pendant les changements de timecodes ;
- présence des liaisons timeline → inspecteur → lecteur → contrôleur ;
- tests V0.4.8.0 et V0.4.8.1 conservés sans régression sur le modèle et le rendu.

Test dédié : `tests/test_subtitle_integration_v0482.py`.

## Vérification Windows recommandée

1. Ouvrir un projet contenant des sous-titres, activer leur affichage puis
   sélectionner un segment sur ST.
2. Le déplacer et étirer son bord droit, puis annuler et rétablir.
3. Double-cliquer le segment et vérifier que la bonne ligne est sélectionnée
   dans l’espace Sous-titres.
4. Glisser le texte verticalement dans le lecteur, puis comparer sa position
   avec l’export.
5. Verrouiller ST et vérifier que sélection et lecture restent possibles mais
   que déplacement, suppression et édition sont refusés.
6. Masquer ST et vérifier que le son, la vidéo et les timecodes restent
   inchangés.
