# Sous-titres stylés — référence et feuille de route (V0.4.8.x)

Source visuelle : **Typulse Subtitle Factory** (extension CEP Premiere Pro de
Clément, v1.12.0). Typulse insère des modèles `.mogrt` After Effects ; Cuvio
ne peut pas lire ces modèles et **recrée chaque style en natif** (moteur
DirectWrite des titres). Les aperçus d’origine sont dans
`docs/subtitle_style_references/` (SVG/PNG fixes) et
`docs/subtitle_style_references/sheets/` (6 images réparties sur l’animation
de chaque style, extraites des vidéos de démo Typulse 720×404, 24 i/s).

## Feuille de route

| Version | Chantier | Résultat attendu |
|---|---|---|
| **0.4.8.0** | Contrat graphique | `SubtitleTrackSettings` (style partagé, incrustation, visibilité, verrouillage, position), `SubtitleWord` (timings Whisper par mot), négociation `subtitle_track_v1`, aucun changement visuel des anciens projets — **fait** |
| **0.4.8.1** | Première piste graphique native | Style « Clean » dans le lecteur et à l’export, moteur DirectWrite. Textures partagées dans le lecteur et pré-rendu mis en cache sous forme d’une unique vidéo transparente pour l’export — **fait** |
| **0.4.8.2** | Intégration complète | Piste dédiée dans la timeline, inspecteur, sélection, édition dans le lecteur, déplacement vertical, visibilité, verrouillage et undo/redo — **fait** |
| 0.4.8.3 | Bibliothèque des 17 styles | Voir le tableau ci-dessous |
| 0.4.8.4 | Mot à mot et animations | Timings Whisper, surlignage, Karaoke, Emphasis, Typewriter, regroupement automatique, conversion facultative en titres |
| 0.4.8.5 | Consolidation | Milliers de segments, cache, vertical/4K, 24–60 i/s, SRT/VTT, export incrusté, polices manquantes, égalité lecteur/export |

## Les 17 styles

Identifiant Cuvio → clé Typulse. Les noms de marques (TikTok, MrBeast,
Akira…) ne sont pas repris dans l’interface.

| Id Cuvio | Nom affiché | Clé Typulse | Police Typulse | Aspect (mesuré sur les vidéos) | Animation |
|---|---|---|---|---|---|
| `clean` | Clean | clean | Poppins Bold | Blanc, sans contour, minimal | Mots qui apparaissent un à un (« Clean » → « Clean Pop » → 2ᵉ ligne) |
| `block` | Block | block | Heebo ExtraBold | Cartouche violet `#7058D8` arrondi (rayon ≈ 27 % de la hauteur), bordure blanche épaisse, texte blanc | 2ᵉ ligne en fondu (semi-transparente puis pleine) |
| `marker` | Marker | marker | Permanent Marker | Majuscules noires écriture main sur forme papier déchiré blanc cassé `#F5F2ED` | Quasi fixe (modèle 5 s) |
| `karaoke` | Karaoke | karaoke | Heebo SemiBold | Texte blanc ; mot courant sur pastille bleue arrondie `#0048C8` | Mot par mot, la pastille suit le mot prononcé |
| `emphasis` | Emphasis | emphasis | Montserrat Black | Majuscules blanches, contour noir ; ligne/mot accentué jaune `#F8E800`, plus grand | L’accent jaune passe d’une ligne à l’autre |
| `typewriter` | Typewriter | typewriter | Heebo ExtraBold | Blanc gras | Lettres tapées une à une avec curseur « \| » |
| `arch` | Arch | arch | Owners XNarrow Black | Majuscules très condensées orange `#F8A028` (dégradé), contour noir épais + ombre portée dure en bas à droite, 2ᵉ ligne plus grande, légère courbure | Léger rebond/oscillation |
| `slant` | Slant | slant | Owners Narrow Bold Italic | Chaque ligne dans une bande orange `#F8A010` inclinée à bord noir, texte rouge `#E00000`, petites étincelles | Bandes qui entrent par la gauche (essuyage), sortent à droite |
| `comic` | Comic | comic | Inter Bold | Bleu `#2080F8` contour noir très épais (départ blanc) | Pop puis passage au bleu |
| `kinetic_blur` | Kinetic Blur | motionBlur | Poppins Black Italic | Majuscules italiques blanches, contour gris | Entrée rapide avec flou de mouvement horizontal |
| `rgb_glitch` | RGB Glitch | glitch | Raleway Black Italic | Majuscules italiques blanches | Entrée avec décalage RVB cyan `#00D8FF` / rouge `#FF315F` et tranches déplacées, puis stabilisation |
| `black_white` | Black & White | obviously | Obviously SemiBold | Texte blanc sur cartouches noirs serrés, un par ligne | Cartouches qui apparaissent ligne par ligne |
| `slide` | Slide | slide | FortXCond Black Italic | Majuscules condensées italiques blanches + copies d’écho jaune→orange→rouge décalées | Glissement avec traînée d’échos |
| `spin` | Spin | spinning | Sofia Sans Extra Condensed Black Italic | Ligne 1 blanche, ligne 2 jaune `#F8F800`, contour noir | Entrée en rotation |
| `social_pop` | Social Pop | tiktok | Heebo Bold | Cartouche blanc arrondi, texte noir | Mots qui passent de gris à noir au fil de la parole |
| `creator_impact` | Creator Impact | mrBeast | Komika Axis | Majuscules style BD blanches, contour noir épais + ombre | Mots qui « claquent » avec flou de mouvement |
| `speed_italic` | Speed Italic | akira | Akira Expanded Bold | Majuscules très larges italiques blanches, légère lueur | Très courte (0,5 s) |

### Polices

Libres (OFL, intégrables) : Poppins, Heebo, Montserrat, Inter (déjà
embarquée), Raleway, Permanent Marker, Sofia Sans Extra Condensed.
Commerciales chez Typulse, à remplacer par un équivalent libre : Akira
Expanded → Unbounded/Syncopate ; Owners (X)Narrow → Oswald (déjà embarquée) ou
Anton ; Komika Axis → Bangers ; Obviously → Archivo (Archivo Black embarqué) ;
FortXCond → Barlow Condensed Black Italic. Vérifier chaque licence avant
intégration (V0.4.8.3) ; repli propre si police absente (V0.4.8.5).

## Leçons de Typulse à reprendre

Logique de minutage (`client/core.js`, `buildTimingPlan`) :

- Chaque style a une durée native (`nativeDuration`) : 0,5 s (speed italic),
  1,42 s (arch), 5 s (comic, marker), 2 s pour les autres.
- Problème connu côté Premiere : les zones protégées « Responsive Design –
  Time » des MOGRT (Arch, Slant, Typewriter, MrBeast) gardent une durée fixe ;
  un sous-titre plus court écrase/tronque l’animation. **En natif, Cuvio
  calcule l’animation à partir de la durée réelle du sous-titre : ce problème
  disparaît par construction.**
- Mode adaptatif : entrée et sortie = 18 % de la durée chacune, plafonnées à
  0,25 s, minimum 2 images ; maintien minimum 0,1 s.
- Mode statique : en dessous de 12 images, texte fixe (plus lisible qu’une
  transition de 1–2 images).
- L’accent interne est sauté quand le budget est insuffisant.
- Le SRT est trié par début ; les chevauchements sont comptés et signalés.

## Contrat 0.4.8.0 (implémenté)

- `SubtitleWord(text, start_us, end_us, probability)` : la transcription
  conserve désormais chaque mot ; scission/fusion/édition des horaires les
  préservent, une modification du texte les retire (réalignement en 0.4.8.4).
- `SubtitleTrackSettings` : `burn_in` (faux par défaut → aucun changement
  visuel), `visible`, `locked`, `style_id` (17 ids), `style` (`TitleStyle`,
  tailles pensées pour un petit côté de 1080 px puis mises à l’échelle),
  `position_y_percent` (80 %), `max_lines` (2), `word_timing_mode`
  (`cue`/`word`), `style_parameters`.
- `AppController.set_subtitle_track_settings()` : une étape d’historique,
  fusion partielle du style, verrouillage respecté.
- Fonctionnalité `subtitle_track_v1` exigée seulement si des mots ou des
  réglages non par défaut existent : une ancienne version refuse le projet au
  lieu de perdre ces données.

## Piste graphique 0.4.8.1 (implémentée)

- Une case dans l’éditeur active l’affichage dans le lecteur et
  l’incrustation à l’export. Elle reste désactivée par défaut pour les anciens
  projets.
- Chaque segment devient uniquement une couche `TitleClip` transitoire : il
  n’est ni ajouté à la timeline des titres, ni sérialisé dans le projet.
- Le lecteur passe par le cache de textures DirectWrite/Direct2D déjà partagé
  par les titres. Deux segments sont préparés immédiatement et les suivants
  sont préchauffés en arrière-plan pour ne pas retarder Lecture.
- L’export compose ces mêmes textures sur une piste RGBA sans perte, mise en
  cache, puis fournit un seul calque transparent à FFmpeg. Le nombre d’entrées
  d’export ne dépend donc plus du nombre de segments.
- Le chemin audio ne charge ni DirectWrite ni les textures : l’activation des
  sous-titres ne modifie pas le mixage ni sa synchronisation.

## Intégration 0.4.8.2 (implémentée)

- Une piste **ST** dédiée apparaît au-dessus des pistes vidéo. Les segments
  peuvent être sélectionnés, déplacés dans le temps et étirés par leur bord
  droit sans devenir des `TitleClip`.
- La piste possède ses propres commandes de visibilité et de verrouillage.
  Une piste verrouillée reste sélectionnable, mais aucun texte, timecode,
  emplacement ou réglage graphique ne peut être modifié.
- La sélection ouvre un inspecteur contextuel avec texte, début, fin,
  position verticale, visibilité et incrustation. Un double-clic ouvre le
  même segment dans l’espace Sous-titres complet.
- Dans le lecteur, un clic sélectionne le sous-titre et un glisser vertical
  déplace toute la piste. Le lecteur ne propose volontairement ni rotation ni
  redimensionnement : ces propriétés appartiennent aux titres, pas aux
  sous-titres.
- Chaque modification passe par le contrôleur et l’historique commun :
  annuler/rétablir restaure simultanément texte, timecodes et réglages de piste.
- Les médias déposés sur la piste ST sont automatiquement dirigés vers la
  piste vidéo supérieure ; la piste de sous-titres ne peut donc jamais
  recevoir accidentellement un clip ou une transition vidéo.

## Mot à mot (V0.4.8.4)

- Réglage de piste `word_effect` : `none`, `highlight` (surlignage), `karaoke`,
  `emphasis` (mot clé), `typewriter`, `reveal` (mots qui apparaissent),
  `pending` (mots à venir grisés). Chaque style de la galerie applique son
  effet par défaut (Clean → apparition, Karaoke → pastille, Emphasis → mot
  clé, Typewriter → machine à écrire, Social Pop → mots grisés).
- Couleurs dans `style_parameters` : `accent_rgba`, `highlight_rgba`,
  `highlight_text_rgba`, `pending_text_rgba`.
- Mot clé : le mot écrit `*entre étoiles*`, sinon le plus long (≥ 4 lettres).
  Les étoiles ne sont ni affichées ni exportées en SRT.
- Rendu : une couche par état (`subtitle:<cue>~<n>`). Chaque image est
  composée à partir de rendus DirectWrite complets de même géométrie (base,
  variantes de couleur, sonde blanche aux effets invisibles qui localise
  chaque mot). Le lecteur et l'export utilisent les mêmes PNG.
- Les minutages Whisper sont gardés lors d'une correction de texte : les
  mots inchangés gardent leur temps, un mot corrigé prend celui du mot
  remplacé.
- « Convertir en titres » : un titre modifiable par sous-titre (même texte,
  style et position), la piste ST est masquée. Une seule annulation.

## Consolidation (V0.4.8.5)

- Les changements de sous-titre et d'état mot à mot sont calés sur la grille
  d'images de la séquence (24, 25, 29,97, 30, 50, 60 i/s) : le lecteur et
  l'export changent sur la même image.
- Recherche indexée (bisect) : des milliers de sous-titres sans ralentir le
  lecteur. Le lecteur prépare seulement les ~300 couches à venir.
- Export incrusté : la piste pré-rendue est une bande horizontale de
  l'image (8 fois plus rapide en 4K vertical), composée sur plusieurs
  fils, puis placée par l'export (`*.band.json`).
- SRT tolérant (balises, numéros absents, blocs cassés ignorés) et WebVTT
  en import comme en export.
- Police absente du PC : remplacée par Inter, à l'identique dans le lecteur
  et l'export, avec un avertissement dans la galerie et le diagnostic.
- Cache de textures : 4000 images et 3 Go au maximum ; seules les 6
  dernières pistes pré-rendues sont gardées.

## Animations de mouvement (V0.4.9.0)

- Réglages de piste `entry_animation`, `exit_animation` (catalogue des
  animations de titres, sans Typewriter et Word Bounce) et
  `animation_speed_percent`. Durées du catalogue définies à 30 i/s,
  converties pour garder les mêmes secondes à 24 ou 60 i/s.
- Chaque style a son entrée : Block → Fade In, Marker/Comic/Emphasis/Social
  Pop → Pop, Arch → Bounce In, Slant → Reveal, Kinetic Blur/Slide/Speed
  Italic → Whip In, RGB Glitch → Blur In, Black & White → Rise & Settle,
  Spin → Spin In, Creator Impact → Elastic In.
- Le moteur d'animation des titres (`effective_title_values`) anime aussi
  les sous-titres : les couches mot à mot reçoivent
  `_animation_preview_offset/source_frames`, donc l'animation suit l'horloge
  du sous-titre et ne redémarre pas à chaque mot.
- Export : une image par image de la piste pendant les mouvements, dessinée
  par `draw_title_texture` (mêmes calculs que le lecteur) ; la bande
  s'agrandit pour contenir tout le trajet.
