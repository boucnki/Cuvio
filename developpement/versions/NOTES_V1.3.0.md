# Cuvio V1.3.0 — sous-titres sur musique, outils plus rapides, tous les PC

## Sous-titres
- **Une chanson n'est plus transcrite comme une voix française.** Quand la séquence ne
  contient que des sons (mp3, wav, ogg…) et que c'est surtout de la musique (reconnu par
  YAMNet, fourni avec Cuvio), « Générer les sous-titres » passe tout seul aux **Paroles de la
  musique** : paroles exactes cherchées en ligne (artiste et titre devinés du nom du fichier),
  puis écoute adaptée au chant, langue détectée. Avant : « Sous-titres par Jérémy Diaz ».
- Langue : **détection automatique par défaut** (le dernier choix fait à la main est gardé).
- Une musique coupée en plusieurs morceaux reste une seule chanson (le début était perdu).
- Les génériques inventés par Whisper sur une musique (« Sous-titres par … », « Subtitles
  by … ») sont supprimés.

## Outils qui chargent
- **Préparation du son 10 à 40 fois plus rapide** pour les sous-titres, les paroles, « Qui
  parle ? » et le montage par le texte : chaque clip est décodé seul et mixé directement, au
  lieu de rendre tout le montage (86 s -> quelques secondes chez Clément, séquence de 15 min).
- **PC sans carte NVIDIA** : la qualité « Précis » (5 à 10 fois plus lente sans carte) passe
  automatiquement en « Rapide » (même écoute), avec un message.
- Travaux en parallèle dosés selon le processeur et la mémoire (portables 2 cœurs / 8 Go).

## Lecture
- Après un saut de la tête de lecture, l'image revient tout de suite sur les vidéos
  jusqu'au 1080p : la carte graphique n'est plus réveillée pour une petite image (1,3 à 6 s
  chez Clément sur une vidéo 640x360).

## Tous les PC
- **Chemins avec apostrophe** (« L'équipe », « Mes vidéos d'été ») : détourage, flou des
  visages, recadrage qui suit, stabilisation, transitions texte/logo et rembobinage échouaient.
  Corrigé (échappement FFmpeg) ; toute la suite de tests passe dans un dossier
  « Clé ment's dossier (test) ».
- **Petits écrans** (portable 1366x768 à 125 %) : les fenêtres ne dépassent plus de l'écran
  (les boutons du bas restaient inaccessibles).
- Testé avec le FFmpeg 8.1 et le FFmpeg « master » ; PC à 2 cœurs, sans carte graphique.
