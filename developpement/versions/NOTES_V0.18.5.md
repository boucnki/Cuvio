# CutDeck V0.18.5 — CutDeck ne gèle plus pendant que Claude travaille

Notes de la V0.18.4 : `developpement/versions/NOTES_V0.18.4.md`.

Ton dernier diagnostic comptait 288 petits gels de l'interface, chacun de 0,4 à 0,6 s. Ils venaient de trois causes, toutes corrigées. Le disque en veille faisait aussi échouer l'export.

## Les gels

- **Disque D: en veille** : CutDeck vérifie très souvent que tes rushs existent (lecteur, proxys, médias hors ligne). Sur un disque externe endormi, chaque vérification pouvait bloquer une demi-seconde. Une réponse lente est maintenant gardée en mémoire 5 secondes. Une réponse rapide n'est jamais gardée, donc un fichier déplacé se voit tout de suite.
- **Journal de diagnostic** : il était ouvert puis refermé à chaque ligne écrite, et l'antivirus le vérifiait à chaque ouverture. Il reste maintenant ouvert.
- **Actions de Claude** : chaque petite opération redessinait toute la timeline, le lecteur et l'inspecteur. Un réglage de 3 clips donnait 3 rafraîchissements complets. Maintenant il n'y en a qu'un par outil, à la fin, et chaque outil reste une seule étape « Claude : … » (Ctrl+Z).

## Export : « Médias introuvables »

Ton premier export de claudeM3 avait échoué parce que le disque D: dormait, alors que le même export a marché 12 s plus tard. Désormais, si des rushs manquent sur un disque désigné par une lettre (D:, E:…), CutDeck attend jusqu'à 15 s qu'il se réveille. S'il ne répond toujours pas, le message nomme le disque et demande s'il est bien branché.

## À essayer

- Demande à Claude un gros habillage (beaucoup d'effets, de sons, de titres) et regarde si CutDeck reste fluide pendant qu'il travaille.
- Exporte juste après avoir branché ou réveillé le disque D:.
- Envoie-moi le ZIP de diagnostic : je compterai les gels restants.
