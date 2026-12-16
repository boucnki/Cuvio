# CutDeck V0.13.9 — Clôture de la V0.13 : performances

Dernière version de la V0.13. Elle s'appuie sur tous tes diagnostics (du 19 octobre au 9 novembre), là où la lecture chutait ou se figeait.

**Lecture : la vraie cause des chutes d'images**
- Sous Windows, l'image et le son arrivent de FFmpeg par un « tuyau » de 4 Ko. Une image d'aperçu en demandait ~130 lectures, et chacune devait attendre son tour face aux autres calculs de CutDeck (sous-titres, analyses).
- Mesuré : avec trois calculs en parallèle, 0,7 image/s seulement. C'est ce qui figeait l'image (13 s dans ton dernier diagnostic) et désynchronisait le son.
- Maintenant : tuyau de 4 Mo (une image en une ou deux lectures) et partage du temps entre calculs toutes les 1 ms au lieu de 5. Même test : 219 images/s.

**Démarrage de la lecture**
- Après plus de ~7 s de pause, Windows endort la carte son : chaque Lecture attendait 0,75 à 0,95 s, l'image restait figée au départ.
- CutDeck garde la sortie son éveillée avec un flux de silence inaudible. Le démarrage passe à ~50 ms, comme quand on relance tout de suite.

**Sous-titres pendant la lecture**
- Pendant la lecture, seuls les sous-titres des 3 prochaines secondes sont dessinés. Le reste du projet attend la pause, au lieu de prendre le processeur au son et à l'image.
- La liste des sous-titres à préparer ne se calcule plus dans l'interface (jusqu'à 1 s bloquée à chaque changement de style, et toutes les 45 s en lecture).
- La mémoire des sous-titres déjà mis en page passe de 96 à 1024 sous-titres : un long projet n'est plus recalculé en boucle.

**Retours à la ligne directement dans le lecteur**
- Clique un sous-titre, puis un mot : il est entouré en jaune.
- Entrée : le mot passe à la ligne du dessous. Suppr : il remonte à la ligne du dessus. ← → : mot voisin. Échap : terminé. Un Ctrl+Z annule.
- Suppr ne supprime plus le clip sélectionné tant qu'un mot est choisi.
- Fonctionne sur tous les styles essayés (173 cas sur 174 : 29 styles × 6 phrases).

**Sous-titres sur 2 lignes : karaoké et surlignage**
- Quand un sous-titre était coupé automatiquement en 2 lignes, les styles Karaoké, Surligneur… plaçaient la pastille ou la couleur à cheval sur les deux lignes. Les mots sont maintenant retrouvés ligne par ligne.

**Diagnostic plus précis**
- Si l'interface reste bloquée plus de 0,4 s, le diagnostic note l'endroit exact du code et la durée (« ui_stall »). Les prochains ralentissements pourront être corrigés à coup sûr.

Tous les tests réussissent ; banc de parité lecteur/export : 67 scènes sur 67 conformes.
