# CutDeck V0.11.5 — Correctif du plantage

**Le plantage** (« erreur inattendue », puis CutDeck ne répond plus) venait de la lecture depuis le rendu d'aperçu, pas d'Inverser.
- Pour relire les morceaux déjà rendus, CutDeck écrivait un petit fichier temporaire, mais oubliait de le refermer.
- À la fin de la lecture, Windows refusait de supprimer ce fichier « utilisé par un autre processus ».
- Cette erreur arrêtait le fil de lecture : l'image se figeait et la fenêtre d'erreur apparaissait.

Corrigé : le fichier est refermé tout de suite. Et désormais, une erreur dans la lecture ne peut plus bloquer CutDeck : elle est notée dans le diagnostic et la lecture s'arrête proprement.

**Inverser.** Ton essai portait sur 55 s de 4K, pendant que la lecture et le rendu d'aperçu tournaient aussi. C'est beaucoup pour le PC.
- En 4K, Inverser traite maintenant un morceau à la fois, en priorité basse.
- Le rendu d'aperçu se met en pause pendant l'inversion.
- Le son à l'envers (le « bruit » que tu as entendu : une voix lue à l'envers) est coupé sur le clip inversé. Décoche « Muet » dans l'onglet Audio pour l'entendre.

**Autre correctif** (vu dans le journal des plantages de la V0.11.3) : la forme d'onde d'une vidéo pouvait arriver après la reconstruction de la frise et provoquer une erreur. Elle est maintenant ignorée dans ce cas.

637 tests réussis.
