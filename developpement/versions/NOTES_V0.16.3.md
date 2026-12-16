# CutDeck V0.16.3 — Export réparé, paroles calées sur le chant

Notes de la V0.16.2 : `developpement/versions/NOTES_V0.16.2.md`.

## Export de MM3 en échec

Deux erreurs dans ton diagnostic :
- **L'échec final (« WinError 32 … utilisé par un autre processus »)** : depuis la V0.16.2, les morceaux suivants se préparent pendant que les premiers s'encodent. Chaque morceau a sa piste de sous-titres pré-calculée, et le ménage du cache (6 pistes gardées) supprimait celles de morceaux encore en cours d'encodage. Le ménage attend maintenant la fin de l'export, et un fichier encore ouvert n'arrête plus rien.
- **Deux morceaux refusés par la carte** (« Invalid too big… 738x1312 ») : les plans avec zoom punch calculent leur recadrage animé en pixels de l'original ; réduits d'abord sur la carte, l'image était trop petite. Ces plans gardent le décodage par la carte, mais plus la réduction. Ils avaient été refaits au processeur, d'où une perte de temps.
- Vérifié ici, carte simulée : un montage 4K avec zooms punch, sous-titres incrustés et 10 morceaux s'exporte sans reprise ni erreur.

## Paroles : calées sur ce qui est chanté

Les paroles en ligne ont des dates, mais pour *leur* version du morceau : décalées, ou qui dérivent sur un clip officiel.
- **L'écoute a toujours lieu maintenant** : Whisper écoute la chanson (la musique seule), puis chaque ligne trouvée en ligne est posée **à l'instant où ses mots sont réellement chantés**. Les mots reconnus gardent leur moment exact (utile pour l'effet mot par mot).
- Une ligne que Whisper n'a pas entendue suit l'écart de ses voisines ; un refrain reconnu au mauvais endroit est écarté.
- Ensuite, chaque ligne n'est déplacée que de 90 ms au plus, vers un temps ou un demi-temps.
- Si l'écoute échoue (modèle absent, carte…) : les dates de la fiche, comme avant.
- Ça prend le temps d'une écoute (environ 30 s à 1 min pour une chanson en « Précis », plus le chargement du modèle la première fois).
- Le diagnostic note combien de lignes ont été entendues et le décalage trouvé (`lyrics_aligned`).

---

## À tester

1. **Réexporter MM3** (même montage, Discord) : il doit aller au bout. Note la durée.
2. Sous-titres › Paroles de la musique… sur la même chanson : les lignes doivent apparaître quand elles sont chantées, du début à la fin.
3. Envoie le diagnostic complet après (menu Diagnostic).
