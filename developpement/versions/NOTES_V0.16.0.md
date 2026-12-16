# CutDeck V0.16.0 — Huit automatismes de montage

Notes de la V0.15.3 : `developpement/versions/NOTES_V0.15.3.md`. Les V0.15.2 et V0.15.3 n'ont pas encore été testées sur ton PC : ce ZIP les contient, tout est à tester ici.

## Dans « Nouveau montage sur la musique »

- **Ralentis sur les passages calmes** (case cochée) : les plans des passages calmes passent à 50 % de vitesse, **seulement pour les rushs filmés à 50 ou 60 i/s** (un rush à 25/30 i/s saccaderait : il reste à vitesse normale).
- **Marqueurs des parties de la musique** (case cochée) : un marqueur nommé — Calme, Montée, Fort — au début de chaque partie, dans la règle de la timeline (et donc dans « Chapitres YouTube »).
- **Titre d'ouverture / Texte de fin** (deux champs, vides = rien) : le titre arrive en grossissant sur les premières mesures et s'efface ; le texte de fin occupe la dernière mesure. Ce sont des titres normaux, modifiables.
- **Sourires** : parmi les moments avec un visage, ceux où la bouche est large (sourire probable) sont préférés. C'est une estimation à partir des repères du visage, pas une reconnaissance de personne. Les rushs sont réanalysés une fois (l'ancien cache ne sert plus).

## Nouvelles commandes (menus, Ctrl+K)

- **Musique sous la voix** (Montage) : un clic, la musique baisse de 15 dB quand quelqu'un parle et remonte après ; « retirer » pour annuler. (La fonction existait dans le panneau Voix ; elle est maintenant directe.)
- **Harmoniser les couleurs de la sélection** (Montage, ou clic droit › Effets) : sélectionne au moins deux plans ; la référence est le plan sous la tête de lecture (sinon le premier). CutDeck règle exposition, saturation et température des autres pour s'en rapprocher. Vérifié sur un rush assombri, refroidi et désaturé exprès : écart divisé par 5. Les réglages sont visibles dans l'onglet Couleur ; Ctrl+Z annule.
- **Sous-titres : poser sur les temps de la musique** (Sous-titres) : dans une séquence faite sur la musique, le début de chaque sous-titre à moins de 0,16 s d'un temps est posé dessus.
- **Meilleurs moments d'après la parole…** (Sous-titres) : tape des mots (plusieurs recherches séparées par des virgules) ; CutDeck crée une nouvelle séquence avec tous les passages dont le sous-titre les contient, bout à bout, sous-titres compris. Il faut avoir transcrit la séquence.

---

## À tester

1. V0.15.2/V0.15.3 d'abord : démarrage sans gel, export 4K (durée, couleurs), temps visibles + aimant, clic droit « Autre moment », flashs et fondus.
2. Montage musique avec un titre d'ouverture, un texte de fin, des rushs à 60 i/s si tu en as (ralentis) : regarder les marqueurs dans la règle.
3. Sur un vlog avec voix + musique : Montage › Musique sous la voix.
4. Sélectionner 3-4 plans de lumières différentes, tête de lecture sur le plus beau : Harmoniser les couleurs.
5. Sur une séquence transcrite : Sous-titres › Meilleurs moments d'après la parole (ex. « star wars »).
6. Sous-titres › poser sur les temps (séquence musique avec sous-titres).

Envoie le diagnostic complet après le test (menu Diagnostic).
