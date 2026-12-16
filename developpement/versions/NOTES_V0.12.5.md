# CutDeck V0.12.5 — Plantage corrigé, textes déplaçables, export plus rapide

**Plantage « suivi de sujet sur un clip + détourage sur un autre » corrigé.** Les deux IA utilisaient la carte graphique en même temps, ce qui faisait perdre la carte à Windows (erreur 887A0006) puis plantait le logiciel. Maintenant, tous les calculs sur la carte passent un par un ; si la carte lâche quand même, CutDeck continue sur le processeur au lieu de planter, et le message d'erreur Windows (accentué) ne casse plus le journal.

**Texte :**
- la case encadrée « Texte derrière la personne… » est **retirée** du panneau du titre (trop envahissante). On y accède toujours par **clic droit sur le titre › Passer derrière le sujet détouré** et par IA › Détourage › « Ajouter un texte derrière le sujet ». Le panneau n'affiche plus qu'un avertissement discret si le clip en dessous n'est pas détouré.
- **Un texte peut changer de piste** (V2 → V3…) : glisse-le vers le haut ou le bas, ou clic droit › « Déplacer vers la piste ». Refusé s'il chevauche un autre texte de la piste visée.
- *Pourquoi des pistes « GFX » ?* Une piste qui porte un texte est marquée « GFX » (piste graphique). Un nouveau texte va sur une piste GFX libre, sinon sur une piste vide, et seulement en dernier recours CutDeck en crée une. Tu peux maintenant le déplacer où tu veux.

**Export plus rapide :**
- un clip agrandi (zoom) sur la piste du bas reste en vidéo normale de bout en bout, sans toile transparente ni superposition par clip : **−31 % de temps** sur ton montage 4K vertical (42,6 s → 29,5 s pour 8 s de vidéo, mesuré), image identique (PSNR 44 dB) ;
- la copie de la personne (texte derrière) **réutilise le décodeur** du clip au lieu d'ouvrir une deuxième fois le fichier 4K.

692 tests réussis ; banc de parité lecteur/export : 67 scènes conformes.
