# Cuvio V1.10.0 — tests complets sur le PC de Clément

Version préparée en testant Cuvio 1.9.0 installé directement sur le PC de Clément
(portable Intel UHD + GTX 1650, FFmpeg 8.1 livré par Cuvio), avec ses propres vidéos :
H.264 1080p et 4K, AV1 1080p et 4K, VP9, interview de 66 s, vlog de 13 min.

Ce qui marchait déjà (mesuré) : export par la carte NVIDIA (30 s de 1080p en 8 s, 4 clips
mélangés en 12,6 s), lecture de tous les formats au-dessus de 30 i/s, mise à jour de FFmpeg,
code Python précompilé.

## Lecture : démarrage 2 à 3 fois plus rapide en 1080p
La carte NVIDIA servait aussi à réduire les vidéos 1080p. Mesuré : 0,33 à 0,55 s avant la
1re image par la carte, contre 0,14 à 0,22 s par le processeur (qui décode déjà plus de
350 i/s). La carte n'est plus utilisée qu'au-delà du 1080p, où elle reste plus rapide
(4K : 0,55 s contre 0,74 s).

## Sous-titres
- **« Précis » ponctué** : sur un vlog parlé (bruit et musique), « Précis » rendait des
  phrases sans virgules ni points. Chaque passage est maintenant lu seul avec un court
  indice de ponctuation, coupé dans le moment le plus calme (pas au milieu d'un mot).
  Mesuré sur 5 min de vlog : 131 signes de ponctuation, 74 sous-titres, 197 s.
  « Rapide » reste le choix par défaut : 5 min de vlog en 83 à 102 s, 66 s d'interview en
  20 à 34 s, ponctuation correcte sur les deux.
- **Phrases inventées retirées puis relues** : « Sous-titrage FR ? », boucles de points
  (« ............... » à la place de 13 s de parole), mots répétés en boucle, secondes
  « transcrites » sans un seul mot. Le passage est retranscrit à part.
- **« Rapide » protégé des boucles** : un lot ne peut plus produire plus de 224 jetons.
- La phrase de l'indice recopiée seule (« Bonjour à tous ! ») est retirée ; la phrase
  « C'est parti. », souvent collée par Whisper sur des mots mal entendus, n'est plus dans
  l'indice.
