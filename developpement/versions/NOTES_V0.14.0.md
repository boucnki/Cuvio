# CutDeck V0.14.0 — Registre de commandes et Ctrl+K

Première livraison de la V0.14 « Simplicité » : on ne cherche plus, on tape.

**Ctrl+K : trouve et lance n'importe quelle commande**
- Tape ce que tu veux faire (« exporter », « couper », « sous-titres », « supprimer »…) : la recherche ignore les accents et les majuscules, et comprend aussi des mots proches (« rendu » trouve Exporter, « scinder » trouve Couper à la tête).
- Rien tapé : tes dernières commandes sont en haut (↻). ↑ ↓ pour choisir, Entrée pour lancer, Échap pour fermer.
- Le raccourci est affiché à droite de chaque commande.
- Une commande qui ne peut pas partir est grisée, et la palette dit pourquoi (« Sélectionne d'abord un clip dans la timeline. »).

**Un seul registre derrière tout**
- Chaque commande a un nom, un groupe, ses raccourcis, et la raison pour laquelle elle est grisée. Les menus, les raccourcis clavier et la palette lisent tous le même registre : plus aucune action n'existe en dehors.
- Les menus gardent la même disposition. Survole une entrée grisée : l'infobulle explique pourquoi. Un raccourci grisé ne fait rien (la raison est dans le menu et la palette).
- Exporter, Exporter l'image, Couper à la tête et Arrêt sur image sont grisés quand la timeline est vide, au lieu de te répondre après coup.
- Pendant que la fenêtre Sous-titres a le clavier, les commandes de montage sont grisées avec la raison, comme avant mais maintenant visible.

**Raccourci changé**
- Ctrl+Maj+E servait à la fois à « File d'exports » et à « Montage par le texte » (le second ne partait jamais). « Montage par le texte » passe à Ctrl+Maj+M ; Ctrl+Maj+E reste pour la file d'exports. Un test vérifie maintenant qu'aucun raccourci n'est utilisé deux fois.

**Nouvelles commandes (palette)**
- Aller à l'onglet Médias, Texte ou IA ; agrandir / restaurer la timeline.
- Sous-titres : choisir un style, corriger le texte et les lignes (ouvre directement le bon onglet).
- Médias : ajouter au montage et retirer de la bibliothèque les médias choisis.

Suite : V0.14.1 (clic droit par contexte et raccourcis type Premiere, avec éditeur de raccourcis).

Tous les tests réussissent ; banc de parité lecteur/export conforme.
