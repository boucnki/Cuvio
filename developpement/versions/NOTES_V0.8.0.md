# CutDeck V0.8.0 — visages : détection et flou

Première étape de la V0.8 « Visages et suivi ». Suite prévue : V0.8.1 recadrage auto 9:16
à l'export, puis V0.8.2 suivi d'un sujet (texte/image collé).

## Nouveau : section « Visages » (panneau Outils IA du clip)
- **Analyser les visages** : CutDeck cherche les visages du clip (environ 10 images par
  seconde) et regroupe chaque personne en une ligne, avec sa vignette et son temps à
  l'écran. Il reconnaît aussi les visages de profil et les petits visages (nouveau
  détecteur YuNet, fourni avec CutDeck, licence MIT).
- **Tu choisis qui flouter** : cases à cocher. Par défaut : tous les visages sauf le
  visage principal. Une détection douteuse (un objet pris pour un visage) est marquée
  « peu sûr » et n'est pas cochée.
- Double-clic sur une ligne : le lecteur va à ce visage.
- **Flou ovale doux qui suit le visage**, style Flou ou Flou fort. Un visage qui
  s'approche reçoit un ovale plus grand. Si la détection rate quelques images (moins
  d'une seconde), le visage reste flouté.
- Identique dans le lecteur et à l'export. Fonctionne avec la stabilisation, après une
  coupe (les deux morceaux restent floutés) et sur un arrêt sur image.
- « Voir sans flou dans le lecteur » pour comparer (l'export reste flouté), « Retirer le
  flou », Ctrl+Z.

## Corrigé
- Le mode de stabilisation « Maximale » était perdu à la réouverture du projet.

## Limites connues
- Le flou couvre l'analyse du clip plus 2 s de chaque côté : si tu rallonges beaucoup
  le clip, clique « Analyser de nouveau ».
- Vérifie toujours le résultat avant de publier une vidéo qui doit protéger quelqu'un :
  un visage très flou, masqué ou de dos peut ne pas être détecté.

Validation : 388 tests réussis + essais réels sur tes vidéos stabFaible et stabFort
(lecteur et export, avec et sans stabilisation).
