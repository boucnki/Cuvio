# CutDeck V0.15.2 — Démarrage, export 4K, montage musique « comme un vrai montage »

Notes de la V0.15.1 : `developpement/versions/NOTES_V0.15.1.md`.

## Démarrage et export

- **Plus de blocage de ~8 s au démarrage** : la sortie audio de Windows (lente à réveiller sur ton PC) est préparée en arrière-plan ; un contrôle toutes les 5 s remplace les notifications de Windows si elles tardent (un changement de casque / d'enceintes est repris).
- **Export 4K sur la carte graphique** : les originaux lourds (4K) sont décodés *et réduits* par la carte NVIDIA/Intel/AMD jusqu'à la taille réellement utile (cadre de sortie × zoom du plan) avant d'arriver au processeur. Image finale identique ; le processeur ne manipule plus de 4K. Les plans zoomés, rognés, avec effets, masques, détourage ou stabilisation gardent la voie habituelle. Si la carte échoue : relance automatique sans.
- Le morceau « son » de l'export n'ouvre plus de décodeur vidéo.
- **Les transitions n'empêchent plus l'export rapide en morceaux** : aucune coupure n'est faite à l'intérieur d'une transition (vérifié : images identiques à l'export d'un seul tenant).

## Montage sur la musique

- **Temps visibles** : les temps de la musique sont dessinés dans la timeline (trait plus marqué sur le 1er temps des mesures) et gardés dans la séquence.
- **Aimant** : en coupant, rognant ou déplaçant un plan, le bord s'accroche aux temps (bouton aimant ⌗ de la timeline).
- **Autre moment depuis la timeline** : clic droit sur un plan → *Autre moment* → « Autre moment de ce rush » ou « Autre rush pour ce plan ». Même durée, même place, jamais un passage déjà utilisé ; utilise les analyses gardées (pas besoin de rouvrir la fenêtre). Ctrl+Z annule.
- **Transitions sur les temps forts** (liste dans la fenêtre : automatiques / fondus / flashs / aucune) : flash blanc quand la musique est forte, fondu enchaîné quand elle est douce. Ce sont de vraies transitions de la timeline : modifiables ou supprimables.
- **Photos animées** (case cochée) : zoom lent, en avant puis en arrière en alternance.

---

## À tester

1. Lancer CutDeck : le démarrage ne doit plus se figer ; lire un clip tout de suite.
2. Exporter ton montage musique 4K en Discord : noter la durée (V0.15.1 : à toi de me dire).
3. Nouveau montage sur la musique avec rushs + quelques photos : transitions « automatiques », photos animées.
4. Voir les traits des temps dans la timeline ; tirer le bord d'un plan : il s'accroche.
5. Clic droit sur un plan → Autre moment.
6. Export d'un montage avec transitions (doit rester rapide).

Envoie le diagnostic complet après le test (menu Diagnostic).
