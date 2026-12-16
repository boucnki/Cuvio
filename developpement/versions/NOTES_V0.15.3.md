# CutDeck V0.15.3 — Montage musique affiné, démarrage et export sécurisés

Notes de la V0.15.2 (démarrage, export 4K sur la carte, temps visibles, Autre moment, transitions sur les temps, photos animées) : `developpement/versions/NOTES_V0.15.2.md`. Rien de la V0.15.2 n'a encore été testé sur ton PC : tout est à tester ici.

## Montage sur la musique

- **Vrai flash** : sur un temps fort, l'image qui arrive est presque blanche sur la coupe puis revient à la normale en ~0,2 s (avant : un fondu au blanc, plus mou). Il est fait avec les réglages couleur animés du plan (exposition…) : visible et modifiable dans les propriétés du plan. Les passages doux gardent un fondu enchaîné.
- **Aimant des temps plus doux** : les bords de plans s'accrochent d'abord aux autres clips ; un temps de la musique n'attire qu'à 5 pixels près (avant : 10, ça collait partout).
- **Autre moment plus juste** : l'énergie du plan est estimée par sa longueur en temps (1-2 temps = passage fort → moment qui bouge ; 8 temps = passage calme → moment posé), au lieu d'une valeur fixe.
- **Autre moment sans analyse préalable** : un rush jamais analysé l'est sur place (curseur d'attente, quelques secondes), puis gardé.

## Sécurité

- **Démarrage** : un seul appel à la fois au périphérique audio de Windows (le réveil en arrière-plan et une lecture lancée tout de suite ne se marchent plus dessus). Si le démarrage pose problème : variable d'environnement `CUTDECK_AUDIO_EN_FOND=0` (ancien comportement).
- **Export carte graphique** : le diagnostic note quand la réduction 4K sur la carte est utilisée (`export_gpu_scale`). Si les couleurs de l'export te semblent différentes : `CUTDECK_EXPORT_CARTE=0` pour la couper.

---

## À tester

1. Lancer CutDeck et appuyer sur Espace tout de suite : pas de gel, le son vient.
2. Exporter ton montage musique 4K en Discord : noter la durée (V0.15.1 : 38 min avant les optimisations) ; comparer les couleurs avec l'aperçu.
3. Nouveau montage musique avec rushs + photos, transitions « automatiques » : flashs sur les passages forts, fondus sur les doux, photos animées.
4. Les traits des temps dans la timeline ; tirer le bord d'un plan près d'un temps (il s'accroche) puis un peu plus loin (il reste libre).
5. Clic droit sur un plan → Autre moment → de ce rush / autre rush.
6. Export d'un montage avec transitions : doit rester rapide.

Envoie le diagnostic complet après le test (menu Diagnostic).
