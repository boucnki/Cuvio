# Sous-titres dans Cuvio — guide complet (V0.5.0, fenêtre revue en V0.13.5)

## La fenêtre (V0.13.5)
En haut : la **piste** affichée (une par langue), **Traduire en…**, **⋯** (langue de la
piste, supprimer une langue) et **Incruster dans la vidéo**. Puis deux onglets :
- **Transcription et style** : en haut, Transcrire, langue parlée, qualité (**Précis** =
  moins d'oublis, plus lent), **Mots à reconnaître** (prénoms, titres… séparés par des
  virgules, gardés d'un projet à l'autre), Reconnaître qui parle, Écrire les « euh »,
  découpage, puis Montage par le texte, Qui parle ?, Importer / Exporter SRT, Convertir en
  titres. En dessous, tous les styles en grand ; Taille, **Texte** (couleur), **Contour**
  (couleur et épaisseur, même pour un style sans contour), Animation, Haut / Centre / Bas ;
  le reste sous **Plus de réglages**.
- **Texte** : la liste, la correction du sous-titre choisi et sa **Personne** (aussi par
  clic droit sur une ou plusieurs lignes).

Les fichiers .srt et .vtt ont une seule ligne par sous-titre : Premiere, YouTube ou
Aegisub coupent eux-mêmes.

## 1. Créer les sous-titres
1. Ouvrir la fenêtre **Sous-titres** et cliquer sur **Transcrire le montage**.
   - « Français — rapide » convient presque toujours ; « Précision maximale » est plus lent.
   - Le modèle est téléchargé une seule fois et partagé par toutes les versions de Cuvio.
   - Avec une carte NVIDIA, la transcription l'utilise automatiquement (mode léger
     *int8_float16*, repli automatique en float16 puis sur le processeur si besoin).
2. **Mots par sous-titre** (Auto ou 1 à 12) et **Lignes** (1 ou 2) : modification immédiate,
   sans retranscrire. Cuvio évite les sous-titres « éclair » (moins de ≈ 0,5 s).
3. On peut aussi **importer** un fichier SRT ou WebVTT (sans minutage par mot : les
   animations mot à mot s'affichent alors d'un coup).

## 2. Corriger
- Sélectionner une ligne du tableau : **Début**, **Fin**, **Texte**, puis **Appliquer les
  modifications**. Les mots corrigés gardent leur minutage : les animations restent justes.
- **Mot clé** (liste à côté de Fin) : « Automatique » ou n'importe quel mot du sous-titre.
  Équivaut à écrire le mot `*entre étoiles*`.
- **Style / Position** (sous le texte) : style ou hauteur propre à ce seul sous-titre
  (« Style de la piste » / « Piste » = comme les autres).
- **+ Ajouter**, **Scinder**, **Fusionner**, **Supprimer** (sélection multiple possible).
- **Rechercher…** : barre Rechercher / Remplacer / Tout remplacer (une seule étape annulable).
- Timeline (piste ST) : déplacer ou redimensionner un sous-titre.
- Lecteur : glisser un sous-titre pour changer la hauteur de la piste (ou de ce seul
  sous-titre s'il a sa propre position). Boutons Haut / Centre / Bas.
- **Ctrl+Z** annule chaque action.

## 3. Les sous-titres suivent le montage
Chaque sous-titre suit le clip dont il transcrit le son :
- **déplacer** un clip → ses sous-titres bougent avec lui ;
- **couper** → rien ne change ;
- **rogner** → les mots coupés disparaissent (un sous-titre entièrement coupé est supprimé) ;
- **supprimer** → ses sous-titres sont supprimés ; **avec raccordement** → les suivants
  reculent ;
- **vitesse** → les temps suivent.

Même étape d'annulation que l'action sur le clip. Une piste **verrouillée** ne bouge pas.
Le bandeau orange (Décaler / Supprimer hors timeline) reste disponible en secours.

## 4. Le style
- **29 styles** dans la galerie (défilement vertical) :
  - les 17 d'origine : Clean, Block, Marker, Karaoke, Emphasis, Typewriter, Arch, Slant,
    Comic, Kinetic Blur, RGB Glitch, Black & White, Slide, Spin, Social Pop,
    Creator Impact, Speed Italic ;
  - **Podcast** : mots à venir grisés, mot clé énorme en Black Italic qui grossit ;
  - **Hormozi** (pop + mot clé jaune), **Bubble** (une couleur par mot, rebond),
    **Minimal**, **Surligneur** (bande jaune derrière le mot clé), **Pile** (un mot par
    ligne), **Mot en boîte**, **Soulignement**, **Néon**, **Documentaire**,
    **Dégradé karaoké**, **Rétro 3D**.
  - Appliquer un style règle aussi sa position et son nombre de mots par sous-titre.
- **Taille du texte** : en % de la taille prévue par le style.
- **Animation mot à mot** : surlignage, karaoké, mot clé, machine à écrire, apparition,
  mots grisés.
- **Couleurs ▾** : toutes les couleurs du style choisi (texte, mot clé, couleurs des mots
  de Bubble, bande du Surligneur, boîtes, trait, dégradé, contour, relief, lueur, fond,
  ombre).
- **Options du mot clé** (valables pour tous les styles) :
  - **Mot clé 100–250 %** : sa taille ;
  - **Grossit** : il grossit quand il est dit (décoché : taille normale) ;
  - **Balayage** : sa couleur le traverse de gauche à droite ;
  - **Fantôme** : il reste gris translucide ;
  - **Fondu** : les changements se font en douceur ; sur les styles « phrase entière »,
    les mots apparaissent en fondu ;
  - **Majuscule À Chaque Mot** (prime sur les styles en MAJUSCULES / minuscules).
- **Entrée / Sortie / Vitesse** : mouvement de chaque sous-titre. Entre deux sous-titres
  qui s'enchaînent, pas de fondu de sortie / d'entrée (pas de clignotement).
- **Mes styles** : **Enregistrer…** garde le style actuel sous un nom, disponible dans tous
  les projets (`%LOCALAPPDATA%\Cuvio\mes-styles.json`) ; **Suppr.** le retire.
- Une police absente du PC est signalée en orange et remplacée par Inter.
- Une phrase trop longue passe à la ligne, et un sous-titre trop grand est réduit pour tenir
  dans l'image.

## 5. Lecture
- Les images des sous-titres sont préparées en arrière-plan (3 en parallèle) : la première
  image de chaque sous-titre (et des suivants) en priorité. Juste après un changement de
  style, la toute première lecture peut afficher brièvement l'étape précédente d'une
  animation ; dès la deuxième lecture tout est prêt.
- Chaque sous-titre a un budget de 24 images : sur les phrases très longues, les animations
  deviennent plus courtes.

## 6. Exporter
- Fenêtre d'export : « Incruster les sous-titres dans la vidéo » et « Créer aussi le
  fichier de sous-titres » (.srt ou .vtt, à côté de la vidéo).
- La vidéo exportée change de mot et d'animation sur les **mêmes images que le lecteur**,
  de 24 à 60 i/s, en horizontal comme en vertical 4K.
- « Convertir en titres… » transforme chaque sous-titre en titre libre.

## 7. En cas de problème
Envoyer le diagnostic. Section **SOUS-TITRES** : style, options, nombre d'images par
sous-titre, sous-titres avec style propre. Section **FLUIDITÉ** : images de sous-titres
« pas prêtes à temps » pendant la lecture.
