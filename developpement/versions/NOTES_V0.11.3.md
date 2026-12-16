# CutDeck V0.11.3 — Optimisé pour n'importe quel PC

Quatrième livraison de la V0.11 Fluidité. Elle contient aussi les V0.11.0, V0.11.1 et V0.11.2, pas encore testées : voir `developpement/versions/`.

## CutDeck teste ce que ton PC sait faire
Au premier lancement, en arrière-plan, CutDeck fait de petits essais sur ton PC : quelques secondes, une seule fois. Le résultat est gardé dans `%LOCALAPPDATA%\CutDeck\hardware.json` et refait seulement si la carte, les pilotes ou FFmpeg changent.
- **Lecture des originaux 4K sans proxy.** CutDeck essaie de décoder et réduire la vidéo sur la carte, dans cet ordre :
  - CUDA (NVIDIA) ;
  - Quick Sync (Intel, y compris les puces graphiques intégrées) ;
  - Direct3D 11 (toutes les cartes sous Windows, dont AMD).

  La première qui marche vraiment est gardée.
- **Encodeurs matériels** (proxys, export, Inverser) : NVENC, Quick Sync ou AMF. Chacun est vérifié par un vrai petit encodage. Avant, CutDeck prenait NVIDIA dès que FFmpeg le listait, même sans carte NVIDIA.
- **Processeur** : le nombre de fils de décodage et d'effets suit le nombre de cœurs du PC.

## Ce qui en profite
- **Lecture 4K sans proxy** : réduite sur la carte, quelle que soit la marque (avant : NVIDIA seulement).
- **Proxys** : fabriqués sur la carte quelle que soit la marque. Sans encodeur matériel, la carte réduit quand même l'image et le processeur encode le petit fichier.
- **Inverser** : encodeur matériel NVIDIA, Intel ou AMD.
- **Export** : les originaux lourds (1080p et plus) sont décodés par la carte, avec la voie automatique de Windows, valable pour toutes les marques. Si la carte refuse, l'export repart seul en décodage processeur, puis en encodage processeur si l'encodeur matériel refuse aussi.

Rien ne change sans carte graphique ou avec une carte trop ancienne : tout passe par le processeur, comme avant.

## Diagnostic
- L'en-tête du LISEZ-MOI indique maintenant :
  - les cartes trouvées ;
  - la voie choisie pour la lecture 4K ;
  - l'encodeur rapide ;
  - le résultat de chaque essai (CUDA, Quick Sync, Direct3D 11).
- Le temps de chaque export est noté (`export_timing`), avec l'encodeur et le décodage utilisés.

## Vérifications
- 624 tests réussis.
- Banc de parité : 61/61.
- Je n'ai que le processeur dans mon environnement de test. Les commandes NVIDIA, Intel et AMD sont vérifiées par les tests, mais pas sur de vraies cartes Intel ou AMD. Si une voie échoue sur un PC, CutDeck passe automatiquement à la suivante.
