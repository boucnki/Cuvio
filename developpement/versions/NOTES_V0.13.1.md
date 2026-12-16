# CutDeck V0.13.1 — Montage par le texte

Deuxième livraison de la V0.13 (Voix et parole). Contient aussi la V0.13.0 (sous-titres dans plusieurs langues), que tu n'as pas encore testée.

**Montage par le texte** (menu Sous-titres › Montage par le texte…, Ctrl+Maj+E, ou bouton dans la fenêtre Sous-titres) :
- ta transcription s'affiche comme un texte ; **sélectionne des mots puis Suppr** : ils sont barrés en rouge (encore Suppr : ils reviennent) ;
- **« Repérer les « euh »** » barre d'un coup les hésitations (euh, hum, heu, mmh… ; « ah » et « eh » seulement quand ils sont isolés) ;
- **« Repérer les pauses de plus de 1,0 s »** barre les silences trop longs en gardant **0,15 s d'air** de chaque côté (les deux réglables) ;
- double-clic sur un mot : le lecteur va à ce mot ;
- **« Appliquer les coupes »** coupe tous les passages barrés dans toute la timeline (vidéo, son, titres) et recolle la suite. **Un seul Ctrl+Z** annule tout. Les sous-titres suivent : les mots coupés disparaissent.
- Une piste **verrouillée** n'est pas coupée : verrouille la piste de musique pour qu'elle continue sans saut.

**Coupes recalées sur le son réel** : Whisper place les mots à 0,1–0,2 s près ; une coupe pile à cet endroit mangeait parfois un bout de syllabe. Avant de couper, CutDeck écoute le son du montage et déplace chaque bord de coupe (de 0,12 s au plus) vers le moment le plus calme.

**Écrire les « euh »** : nouvelle case dans la fenêtre Sous-titres, à cocher avant de transcrire. Whisper efface normalement les hésitations ; avec cette case il les écrit, pour pouvoir les couper ensuite. Tant qu'ils ne sont pas coupés, les sous-titres les montrent.

Le montage par le texte demande une transcription avec les temps des mots (pas un import SRT) et la piste de la langue d'origine (pas une traduction).

731 tests réussis ; banc de parité lecteur/export : 67 scènes sur 67 conformes.
