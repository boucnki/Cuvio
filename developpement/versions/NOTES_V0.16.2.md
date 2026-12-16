# CutDeck V0.16.2 — Export, rythme, paroles exactes, lecture

Notes de la V0.16.1 : `developpement/versions/NOTES_V0.16.1.md`.

## Export (ton MM2 : 35 min pour 2 min 55)

Ce que ton diagnostic montre : l'export a perdu 18 min avant même de commencer pour de bon.
1. Les morceaux, avec la carte graphique, ont échoué (3 FFmpeg × 7 décodeurs 4K : mémoire de la carte pleine).
2. CutDeck est alors reparti sur un export **d'un seul bloc**, toujours avec la carte, à 1,4 image/s : il a échoué au bout de 18 min (« Cannot allocate memory »).
3. Seulement ensuite, les morceaux au processeur : 16 min, pendant que **23 proxys de lecture** se calculaient en même temps.

Corrigé :
- **L'export a toute la machine** : la fenêtre des exports bloque le montage tant qu'un export tourne (« Tout annuler » rend la main) ; la lecture, le rendu d'aperçu et les proxys s'arrêtent ; l'export n'est plus en priorité basse.
- **Plus de cascade** : un morceau qui échoue avec la carte est refait tout de suite au processeur, seul ; après deux échecs, les suivants partent directement au processeur. Plus jamais d'export d'un bloc en repli.
- **Moins de décodeurs 4K à la fois** : morceaux de 3 plans pour les rushs 4K, 6 décodeurs sur la carte au plus en tout.
- **L'encodage commence tout de suite** : les morceaux suivants se préparent pendant que les premiers s'encodent (avant : 75 s de préparation des sous-titres avant de commencer).
- Le diagnostic note la durée de chaque morceau (`export_segments_timing`) : on verra exactement ce qui reste lent.
- **Son de l'export** : limiteur à −1 dB. Ta chanson ressortait à +1,4 dB (1175 échantillons écrêtés) : craquements sur les passages forts.

## Rythme (analyse de MM2.mp4)

- Tes coupes tombaient bien sur des temps (à ±15 ms), mais **sur les temps 2 et 4** : la caisse claire, à contretemps de la grosse caisse. C'est l'impression « pas dans le rythme ». Le 1er temps de la mesure est maintenant trouvé par le grave (grosse caisse, basse) et les changements d'accord : sur ta chanson, 100 % des 1ers temps tombent sur la grosse caisse.
- **Tempo exact** : 120,0 BPM (avant : 117,5 affiché, temps datés à ±12 ms). Une musique régulière a une grille parfaitement régulière ; une musique jouée sans métronome garde le suivi temps par temps.
- Un plan de 2 temps commence sur le 1er ou le 3e temps ; un plan de 4 temps ou plus sur le 1er.

## Paroles

- **Paroles exactes en ligne** (LRCLIB, base libre, sans compte) : CutDeck devine l'artiste et le titre d'après le nom du fichier (modifiables), récupère les paroles **déjà calées ligne par ligne**, puis les pose sur les temps. Quelques secondes, sans Whisper.
- Si ta version est un clip avec une intro, CutDeck écoute la chanson et recale les paroles dessus. Si la chanson n'existe qu'en paroles non datées, chaque ligne est posée sur les mots entendus. Sinon : l'écoute comme avant.
- **Écoute plus rapide** : la musique est lue directement au lieu d'un mixage complet du montage (60 s gagnées sur ton essai).
- Une ligne déjà commencée au début de ta musique s'affiche dès le début de la vidéo (avant : les paroles commençaient à 0:30).
- Seuls l'artiste, le titre et la durée sont envoyés à LRCLIB.

## Lecture et son

- **« Chargement de la lecture » sans fin** : une fenêtre de lecture ouvrait 24 rushs 4K d'un coup (plans d'une seconde) ; la carte ne donnait aucune image en 25 s. Maintenant 8 plans 4K au plus par fenêtre.
- **Bugs sonores en lecture** : le son ouvrait aussi les rushs coupés (10 fichiers par passage) et se raccordait toutes les ~10 s. Il ne lit plus que ce qui s'entend (souvent la musique seule) : plus de raccords.
- **Gels de 12 et 15 s** : sur ton PC, chaque question à Windows sur la sortie audio prend 12 à 15 s (SteelSeries Sonar) et bloque tout, même lancée à part. CutDeck pose cette question **une seule fois au lancement** (message « Préparation du son de Windows… » avant la fenêtre) ; un changement de sortie pendant le montage est repris au Lecture suivant, plus en plein travail. Le contrôle toutes les 5 s est supprimé.

## Fenêtre du montage musique

- La bande montre **l'image du rush dans chaque plan**, seulement la partie montée, la règle des secondes, les parties de la musique (Calme / Montée / Fort) et une légende.

---

## À tester

1. Lancer CutDeck : message « Préparation du son de Windows… », puis plus de gel ensuite.
2. **Exporter ton montage musique en Discord** et noter la durée : le montage est bloqué pendant l'export, c'est voulu.
3. Refaire le montage musique sur la même chanson (Auto) : les coupes doivent tomber sur la grosse caisse.
4. Sous-titres › Paroles de la musique… : vérifier artiste/titre, laisser « Chercher en ligne » coché. Les paroles doivent être exactes et commencer au début.
5. Lire le montage à différents endroits (plus de chargement sans fin, son sans raccords).

Envoie le diagnostic complet après le test (menu Diagnostic).
