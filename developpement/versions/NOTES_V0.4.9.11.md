# CutDeck V0.4.9.11 — confort d'édition des sous-titres

## Style et position propres à un sous-titre
Dans **Sous-titre sélectionné**, une nouvelle ligne :
- **Style** : « Style de la piste » (comme les autres), un des 29 styles, ou un de
  **Mes styles** (★). Seul ce sous-titre change (ex. une phrase en Bubble au milieu de
  Podcast).
- **Position** : « Piste » (comme les autres) ou une hauteur propre (5 % = en haut,
  95 % = en bas), par exemple pour ne pas cacher un visage.
- Un sous-titre qui a sa propre position se déplace **seul** quand on le glisse dans le
  lecteur ; les autres continuent de déplacer toute la piste.
- Le style propre est gardé quand on modifie le texte, scinde, fusionne, change le nombre de
  mots par sous-titre, ou quand le montage bouge. L'export en tient compte (bande d'export
  agrandie si un sous-titre est plus haut ou plus grand).

## Rechercher / remplacer
Bouton **Rechercher…** (en bas, à côté de Supprimer) : une barre apparaît au-dessus du
tableau.
- **Suivant** (ou Entrée) : sélectionne le prochain sous-titre qui contient le texte
  (majuscules / minuscules ignorées) et indique combien en contiennent.
- **Remplacer** : dans le sous-titre sélectionné, puis passe au suivant.
- **Tout remplacer** : partout, en **une seule étape annulable**.
- Les minutages mot à mot sont conservés (les animations restent synchronisées).

## Mes styles
À côté de **Couleurs ▾** : liste **Mes styles**, boutons **Enregistrer…** et **Suppr.**
- **Enregistrer…** garde le style actuel sous un nom : style de base, couleurs, options
  (Grossit, Balayage…), animations, position, mots par sous-titre.
- Ils sont enregistrés pour ton compte Windows (`%LOCALAPPDATA%\CutDeck\mes-styles.json`) :
  disponibles **dans tous les projets** et conservés d'une version à l'autre.
- Choisir un nom dans la liste l'applique à toute la piste ; on peut aussi l'appliquer à un
  seul sous-titre (liste Style du sous-titre sélectionné).

## Transcription GPU plus légère (essai)
Sur carte NVIDIA, la transcription utilise maintenant **int8_float16** quand la carte le
permet (environ moitié moins de mémoire vidéo, souvent plus rapide sur une GTX 1650). Si la
carte refuse, CutDeck repasse automatiquement en float16, puis sur le processeur.
Le diagnostic indique le mode utilisé (`compute_type`). Pour revenir à float16 :
variable d'environnement `CUTDECK_TRANSCRIPTION_FP16=1`.

## À tester sous Windows
1. Donner à un sous-titre le style Bubble et une position à 20 % → lecture + export.
2. Rechercher un mot, Tout remplacer, Ctrl+Z.
3. Enregistrer un style perso, le réappliquer dans un autre projet.
4. Transcrire : vitesse et qualité par rapport à avant ; le diagnostic dit
   `compute_type=int8_float16` (ou un repli float16).

Validation : 342 tests réussis + recettes (styles, montage, textes aléatoires, gros projet).
