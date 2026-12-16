# Cuvio V0.24.0 — nouveau nom (ex-CutDeck)

Le logiciel s'appelle Cuvio depuis la V0.24.0. Les versions ci-dessous gardent le nom de l'époque : CutDeck.

---

# CutDeck V0.4.8.2 — intégration complète des sous-titres natifs

Les sous-titres disposent maintenant de leur piste **ST** dans la timeline,
d’un inspecteur contextuel et d’une sélection directe dans le lecteur. Un
segment peut être déplacé ou étiré sur la timeline ; sa position verticale se
règle dans l’inspecteur ou par glisser dans l’image. Visibilité, verrouillage,
suppression et toutes les modifications sont compatibles avec
annuler/rétablir.

Le rendu DirectWrite/Direct2D validé en V0.4.8.1 reste inchangé. Les segments
restent des `SubtitleCue` liés à leurs timecodes et ne sont jamais convertis
silencieusement en titres. Détails : `VALIDATION_V0.4.8.2.md`.

## Première piste graphique V0.4.8.1 conservée

Le style minimal **Clean** peut maintenant être affiché dans le lecteur et
incrusté à l’export depuis la fenêtre Sous-titres. Il utilise exactement le
même moteur DirectWrite/Direct2D et le même cache de textures que les titres.

Le lecteur prépare une petite fenêtre de segments sans bloquer Lecture. Pour
l’export, CutDeck pré-rend toute la piste dans un unique calque transparent
RGBA mis en cache : un projet long ne crée donc pas une entrée FFmpeg par
sous-titre. Le graphe audio reste entièrement indépendant.

Les projets antérieurs conservent leur apparence, car l’incrustation demeure
désactivée par défaut. Détails : `VALIDATION_V0.4.8.1.md`.

## Historique V0.4.7.6.3.1 — filtres et cadence uniforme

Cette itération ajoute trois onglets **Entrée**, **Accent** et **Sortie** sous
la composition actuelle. Chaque onglet filtre réellement la galerie de sa
catégorie tout en conservant les deux vignettes par ligne. Un effet actif est
maintenant signalé par une carte de composition bleue à fort contraste, un
point dans l’onglet correspondant et le badge déjà présent sur sa vignette.

Les accents répétés utilisent désormais toute la zone stable du titre. Avec
quatre répétitions sur un titre de quatre secondes, CutDeck joue un cycle par
seconde et le dernier cycle rejoint proprement l’état neutre à la fin. La
vitesse remodèle chaque cycle sans décaler cette cadence. Le même calcul est
partagé par le lecteur et les expressions FFmpeg de l’export.

Détails : `VALIDATION_V0.4.7.6.3.1.md`.

## Interface V0.4.7.6.3 conservée

La sélection d'un titre ouvre désormais une véritable galerie d'effets au
lieu de menus déroulants difficiles à parcourir. Les 34 animations existantes
sont conservées et réparties entre **Entrée**, **Accent** et **Sortie**, avec
deux vignettes par ligne, une illustration du mouvement, un nom, une courte
description et un indicateur **ACTIF**.

Chaque catégorie affiche sa composition actuelle et propose un bouton
**Retirer**. Les directions sont choisies par des flèches immédiatement
visibles. Le réglage technique en images est remplacé par une **vitesse en
pourcentage** ; les accents disposent en plus de **1 à 8 répétitions**. Les
valeurs par défaut restent identiques aux versions précédentes.

Le lecteur et l'export utilisent le même calcul de cycles. Le format projet V2
reste compatible : les anciens projets gardent leur durée historique, tandis
que les nouveaux réglages enregistrent vitesse et répétitions dans les
paramètres non destructifs du titre.

Détails historiques : `VALIDATION_V0.4.7.6.3.md`.

## Correctif V0.4.7.6.2.2 conservé

Cette itération corrige deux accents de titre qui fonctionnaient dans le
lecteur mais disparaissaient à l'export. **Breathing** conserve maintenant sa
variation d'échelle même lorsque le titre agrandi atteint le plafond de
texture, et **Shake** possède une amplitude sobre mais réellement visible
après réduction d'un projet 4K vers une sortie 1080p.

Les deux exports transmis ont également été contrôlés : leurs flux commencent
à zéro, l'écart de fin audio/vidéo n'est que de 3 ms, et leurs pistes audio
décodées sont identiques. Les titres et la transition n'ont donc introduit ni
décalage structurel ni dérive dans ces fichiers.

Détails historiques : `VALIDATION_V0.4.7.6.2.2.md`.

## Correctif V0.4.7.6.2.1 conservé

Cette itération corrige **Mono discret**, **Documentaire** et les quatre styles
de la famille **Information**. Leur zone typographique est désormais ancrée au
centre de la transformation : le texte reste visible après déplacement,
agrandissement ou application d'une animation, sans modifier les réglages du
titre. Le catalogue, les polices, les effets et les 24 identités visuelles sont
conservés.

Détails : `VALIDATION_V0.4.7.6.2.1.md`.

## Catalogue V0.4.7.6.2 conservé

La bibliothèque contient désormais exactement six familles de quatre styles :

- **Minimal** : Blanc essentiel, Fin espacé, Noir moderne, Mono discret ;
- **Éditorial** : Élégance serif, Magazine italique, Documentaire, Citation fine ;
- **Cinéma** : Générique large, Or classique, Noir & blanc, Festival rouge ;
- **Contour & volume** : Outline blanc, Outline noir, Ombre dure, Néon discret ;
- **Créateur** : Impact jaune, Pop corail, Gaming cyan, Vlog menthe ;
- **Information** : Lower third ligne, Lieu minimal, Date mono, Chapitre éditorial.

Les styles privilégient la typographie, l’espacement, les contours, les ombres,
le volume, les dégradés et les lignes décoratives. Aucun ne repose sur un
cartouche de fond générique. Les anciens titres restent visuellement inchangés,
les favoris/récents intégrés sont migrés vers le style le plus proche, et
appliquer un style ne modifie aucune animation Entrée / Accent / Sortie.

Détails : `VALIDATION_V0.4.7.6.2.md`.

## Polices V0.4.7.6.1 conservées

- **8 familles embarquées** : Inter, Manrope, Oswald, Playfair Display, Lora,
  Space Grotesk, Archivo Black et JetBrains Mono.
- **Rendu identique entre ordinateurs** : les polices sont chargées depuis le
  paquet CutDeck dans Qt et dans DirectWrite, sans dépendre des polices Windows.
- **Licences OFL incluses** : chaque famille conserve sa licence SIL Open Font
  License dans `resources/fonts/licenses`.
- **Repli sûr** : si DirectWrite personnalisé n’est pas disponible, seul le
  titre concerné bascule vers le moteur Qt ; les autres titres restent natifs.
- **Démarrage préservé** : enregistrement Qt unique et collection DirectWrite
  mise en cache au lieu de reparcourir les fichiers à chaque texture.

Détails historiques : `VALIDATION_V0.4.7.6.1.md`.

## Propriétés visuelles V0.4.7.6.0 conservées

- **23 styles de titre intégrés** : nouveaux styles modernes, éditoriaux,
  cinéma, créateur et impact, toujours modifiables après application.
- **Titre déplaçable sur la timeline** : glissez le corps du bloc violet ; le
  bord droit conserve son rôle de réglage de durée et l’aimantation fonctionne.
- **Onglet Effets contextuel** : un titre affiche Entrée / Accent / Sortie ; une
  vidéo réaffiche automatiquement les transitions vidéo.
- **Sortie audio Windows sécurisée** : CutDeck privilégie désormais le PCM
  stéréo 48/44,1 kHz avant les modes natifs multicanaux pouvant rester muets.

Détails historiques : `VALIDATION_V0.4.7.6.0.md`.

## Correctifs V0.4.7.4 conservés

- **Son et image resynchronisés** : l'horloge vidéo suit désormais l'audio
  réellement entendu, et plus l'audio seulement envoyé au pilote Windows
  (environ 250 ms d'avance corrigés).
- **Image + texte fluide** : jusqu'à 8 à 9 fois plus d'images par seconde en
  qualité Plein, 1re image d'une photo 3× plus rapide, export d'images 2× plus rapide.
- 45 nouveaux tests (timeline, annuler/rétablir, synchronisation, performances).

Détails et mesures historiques : `VALIDATION_V0.4.7.4.md`.

## Titres V0.4.7.3.2 conservés

Cette itération termine l’outillage de composition des titres statiques :

- bibliothèque de 10 styles sobres intégrés avec aperçu local ;
- recherche multi-mots et filtres Essentiels, Éditorial, Cinéma et Social ;
- favoris, styles récemment appliqués et styles utilisateur enregistrables ;
- suppression d’un preset sans modifier les titres qui l’utilisaient déjà ;
- zones de sécurité action/titre et axes de centrage dans le lecteur ;
- magnétisme au centre, aux bords sûrs et aux limites de la séquence ;
- bouton **Repères** pour masquer simultanément les guides et le magnétisme ;
- fichier de presets séparé du projet et chargé en mode tolérant aux erreurs.

Les guides servent uniquement au montage et ne sont jamais composés dans la
vidéo exportée. Le schéma projet reste en V2 et l’ABI native reste en version 1.

## Animations V0.4.7.3 conservées

Cette version reconstruit les animations Typulse qui demandaient un vrai
travail de moteur, sans recopier leurs approximations historiques :

- **Typewriter** révèle de véritables graphèmes Unicode ; accents composés,
  emoji ZWJ et drapeaux ne sont jamais coupés en deux ;
- **Word Bounce** anime les mots séparément avec un décalage progressif ;
- **Swing** garde un point d’ancrage haut gauche, centre ou droite stable ;
- **Flip In/Out** simule la profondeur par compression anisotrope et charnière,
  sans exiger un second moteur 3D ;
- **Spiral In/Out** utilise un arc court, borné et sobre ;
- **Shake**, **Wobble** et **Rubber Band** sont déterministes, amortis et
  reviennent exactement aux propriétés manuelles ;
- Typewriter et Word Bounce partagent un atlas PNG adressé image par image par
  le lecteur et l’export ;
- les atlas sont plafonnés à 48 images et environ 48 Mio bruts pour éviter les
  gels et pics mémoire ;
- les propriétés et keyframes manuelles ne sont jamais réécrites.

## Pack dynamique V0.4.7.2 conservé

Cette version ajoute douze animations plus expressives au modèle non destructif
Entrée / Accent / Sortie : Drop In/Out, Bounce In/Out, Whip In/Out, Spin In/Out,
Blur In/Out, Elastic In et Impact.

- amplitudes et rotations volontairement contenues par défaut ;
- directions gauche, droite, haut et bas pour Whip et Blur ;
- rotation horaire ou antihoraire pour Spin ;
- Drop et Bounce amortis sans secousse permanente ;
- Elastic In revient exactement à l’échelle manuelle en fin d’animation ;
- Impact utilise une impulsion d’échelle légère, sans combinaison de filtres
  instable ;
- rotation et flou sémantiques maintenant pris en charge par le graphe export ;
- 26 variantes exécutées réellement par FFmpeg avant livraison.

## Pack essentiel V0.4.7.1 conservé

Cette version active le premier catalogue visuel sur le modèle non destructif
Entrée / Accent / Sortie : Fade In/Out, Slide In/Out, Zoom In/Out, Pop,
Rise & Settle, Reveal, Wipe Out, Pulse et Breathing.

- choix identique dans le panneau Texte gauche et l’inspecteur droit ;
- directions gauche, droite, haut et bas pour les glissements ;
- direction gauche ou droite pour Reveal et Wipe Out ;
- durée réglable en images pour chaque catégorie ;
- réglages par défaut sobres : Zoom In à 85 %, Pulse à 4,5 % et Breathing à
  2,5 % ;
- rendu calculé comme contribution relative aux valeurs/keyframes manuelles ;
- lecteur haute qualité et export alimentés par le même catalogue et les mêmes
  courbes ;
- alpha animé par commandes limitées aux plages utiles, sans filtre par pixel
  pendant toute la durée d’un Fade ;
- adaptation déterministe aux titres courts et conservation de l’horloge lors
  d’une lecture commencée au milieu du clip.

## Fondation V0.4.7.0 conservée

Chaque titre conserve indépendamment une Entrée, un Accent et une Sortie dans
le projet. Remplacer ou supprimer une catégorie ne réécrit jamais les
keyframes manuelles et toutes les opérations passent par l’historique commun.

## Fondation V0.4.6.7 conservée

Cette version étend le moteur natif des titres avec onze propriétés animables :
position X/Y, échelle uniforme/X/Y, rotation, opacité, crop gauche/droite et
flou directionnel (quantité et angle). Chaque propriété possède sa propre
courbe, avec interpolation douce, linéaire ou maintien.

Le lecteur et l’export utilisent le même modèle temporel. Les déplacements
effectués directement dans le lecteur modifient la keyframe courante lorsqu’une
courbe existe, au lieu d’écraser la valeur statique. Le cache de textures tient
désormais compte des échelles non uniformes et le graphe partagé applique le
crop et le flou sans créer de vidéo intermédiaire.

## Base stabilisée conservée

Cette révision corrective ajoute le supersampling adaptatif, borne les surfaces
de composition aux très grands zooms, accélère l’encodage du cache PNG, aligne
l’ordre des titres entre lecteur et export, et active un repli Qt si le premier
rendu natif échoue réellement.

Cette version active le premier flux complet de titres statiques dans
l’interface :

- contour réglable, ombre colorée avec décalage et flou ;
- arrière-plan coloré avec transparence, marges et coins arrondis ;
- interlignage, largeur du bloc et retour à la ligne automatique ;
- marges transparentes calculées automatiquement pour ne découper ni glyphes,
  ni contours, ni ombres ;
- réglages identiques dans le panneau Texte et l’inspecteur ;

- `cutdeck_text_renderer.dll` Windows x64 réellement compilée et intégrée ;
- ABI native 1 avec huit fonctions C exportées et nom non décoré ;
- DirectWrite pour la mesure Unicode et Direct2D/WIC pour le rendu CPU ;
- backend D3D11 WARP demandé en priorité avec repli CPU automatique ;
- la DLL est chargée en priorité par le cache partagé lecteur/export ;

- première image réellement peinte avant le démarrage de l'audio ;
- horloge vidéo doucement asservie au périphérique audio, sans saut brutal ;
- abandon automatique des seules images déjà obsolètes après un blocage UI,
  avec ordre temporel strict empêchant le retour d'une ancienne image ;
- préchauffage du périphérique audio au repos pour accélérer le premier Play ;
- textures et masques des titres préparés avant la lecture ;
- fréquences variables de smartphones normalisées vers une cadence standard
  lorsqu'elles en sont suffisamment proches ;

- correction du plantage `name 'TitleClip' is not defined` au lancement de la lecture ;
- échelle maximale des titres portée de 400 % à 1000 % ;
- durée d’un titre extensible directement avec son bord droit sur la timeline ;

- onglet **Texte** dans le panneau de gauche ;
- raccourci **T**, puis clic directement dans le lecteur comme dans Premiere ;
- bouton d’ajout rapide au centre ;
- clips violets sur des pistes graphiques dédiées ;
- texte, police, taille, gras, italique, alignement, couleur et opacité ;
- position, échelle, rotation et durée ;
- clic direct sur un titre dans le lecteur, cadre de sélection, déplacement,
  redimensionnement par les coins et poignée de rotation ;
- réglages du panneau gauche synchronisés avec l’inspecteur de droite ;
- texte composé depuis la texture native pleine résolution, même en aperçu Auto ;
- modification et suppression depuis l’inspecteur ;
- annuler/rétablir, sauvegarde et réouverture des titres ;
- saisies différées sécurisées avant sauvegarde, export, suppression et changement de projet ;
- paramètres de titres inclus dans le diagnostic CutDeck ;
- cache de textures natif partagé par le lecteur et l’export ;
- repli CPU Qt automatique lorsque la DLL DirectWrite n’est pas disponible.

Le socle natif conservé comprend également :

- schéma projet V2 et migration automatique des projets V1 ;
- stockage versionné de `timeline.title_clips` ;
- négociation explicite des fonctionnalités requises par un projet ;
- mesure Unicode avec DirectWrite ;
- rendu transparent BGRA8 prémultiplié avec Direct2D/WIC en CPU ;
- rendu D3D11 WARP avec retour définitif au CPU en cas d'échec ;
- contexte natif strictement attaché à son thread ;
- références CPU et WARP répétables bit à bit sur une même configuration ;
- test prolongé des créations, destructions et rendus pour détecter les fuites ;
- contrat C ABI 1 toujours stable ;
- compilation Windows x64 reproductible avec CMake et MSVC ;
- schéma projet V2 et migration V1 inchangés.

Les contrats détaillés sont disponibles dans `docs/PROJECT_SCHEMA_V2.md` et
`docs/NATIVE_TITLE_RENDERER_ABI.md`.

## Transitions stables conservées

CutDeck conserve les dix transitions natives simples et variées : quatre
fondus, quatre glissements directionnels, une poussée et l'Obturateur cinéma.

Les transitions Blur, Shake, Whip, Zoom, Distorsion, Fun et les anciens paquets
CutDeck Studio ont été retirés. À l'ouverture d'un ancien projet, seules les
transitions retirées sont converties en fondu enchaîné ; les dix transitions
conservées gardent leur type et leurs réglages.

## Correctifs Windows

- correction du crash `TransitionGraphicsItem already deleted` au relâchement
  d'une poignée de durée ;
- sélection et reconstruction de timeline toujours protégées ;
- démarrage après la première frame décodée ;
- tampon audio ramené à 40 ms ;
- décodage logiciel direct des proxies 480×270, sans initialisation GPU lente.

## Installation

Extrayez entièrement le ZIP, puis lancez `INSTALLER_CUTDECK.cmd`. Le moteur
Python déjà installé peut être réutilisé.

La validation historique exporte les dix transitions en H.264 à partir de
sources H.264 et H.265. Le test du présentateur couvre 24/25/30/50/60 i/s et
29,97/59,94 i/s avec des blocages simulés jusqu'à 200 ms. La latence réelle du
premier Play et la sortie audio doivent néanmoins être vérifiées sur Windows.
