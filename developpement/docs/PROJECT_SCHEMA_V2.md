# Contrat projet Cuvio V2

Le schéma V2 prépare les clips titre sans modifier le rendu des projets V1.

## Règles

- `schema_version` vaut `2` à chaque nouvel enregistrement.
- une charge V1 est copiée puis migrée en mémoire ; le dictionnaire fourni par
  l'appelant n'est jamais modifié ;
- la migration V1 → V2 ajoute uniquement `required_features: []` et
  `timeline.title_clips: []` ;
- les médias, clips, transitions, sous-titres, réglages, états de pistes,
  identifiants et timecodes ne sont ni recalculés ni réordonnés ;
- la migration est idempotente ;
- un schéma futur est refusé explicitement au lieu d'être ouvert partiellement ;
- une fonctionnalité déclarée mais inconnue est refusée pour éviter une perte
  silencieuse lors d'un nouvel enregistrement.

Les très anciens projets possédant la structure historique `project`, `media`
et `timeline`, mais pas de marqueur `schema_version`, sont reconnus comme V1.

Depuis V0.4.6.6, `title_clips[].style` conserve également contour, ombre,
arrière-plan, marges, rayon, interlignage et largeur maximale du bloc. Tous les
nouveaux champs ont des valeurs par défaut neutres : un projet plus ancien
reste visuellement identique après migration.

Depuis V0.4.6.6.1, tout projet contenant un titre annonce aussi
`native_title_styles_v2`. Une version plus ancienne refuse ainsi proprement le
projet au lieu de supprimer silencieusement ces styles lors de l’enregistrement.

Depuis V0.4.6.7, les titres peuvent stocker des courbes indépendantes pour la
position, les trois échelles, la rotation, l’opacité, le crop horizontal et le
flou directionnel. Le marqueur `native_title_animation_v1` est ajouté seulement
si une propriété avancée est utilisée ; les anciens titres statiques restent
compatibles avec le lecteur V0.4.6.6.1.

Depuis V0.4.7.0, `title_clips[].animation` stocke séparément une composition
sémantique versionnée avec au plus une animation `entry`, `accent` et `exit`.
Chaque emplacement conserve un identifiant d’effet, une durée demandée en
images, son activation et des paramètres JSON bornés. Le marqueur
`native_title_animation_composition_v1` est écrit dès qu’un emplacement est
utilisé. Les keyframes manuelles restent dans `property_keyframes` : appliquer,
remplacer ou retirer une animation ne les modifie jamais.

Le plan temporel est recalculé à l’exécution à partir de la cadence de la
séquence. Sur un titre court, les plages sont comprimées sans chevauchement et
la durée demandée n’est pas réécrite dans le projet. Une tranche d’aperçu garde
l’horloge du titre original afin de ne pas rejouer artificiellement l’Entrée.

V0.4.7.1 définit les douze identifiants de recettes du pack essentiel. Ces
recettes ne stockent aucune keyframe générée : elles produisent au rendu des
offsets de position/crop et des multiplicateurs d’échelle/opacité relatifs aux
valeurs manuelles. Le lecteur et l’export consomment le même identifiant, la
même plage en images, la même direction et les mêmes paramètres bornés.

V0.4.7.2 ajoute les identifiants `drop_in`, `drop_out`, `bounce_in`,
`bounce_out`, `whip_in`, `whip_out`, `spin_in`, `spin_out`, `blur_in`,
`blur_out`, `elastic_in` et `impact`. Ils utilisent le même schéma de
composition V1 : aucun nouveau champ projet n’est requis. Les amplitudes,
angles, directions et quantités de flou restent des paramètres bornés ; les
propriétés manuelles et leurs keyframes ne sont jamais remplacées.

V0.4.7.3 ajoute `typewriter`, `swing`, `flip_in`, `flip_out`, `spiral_in`,
`spiral_out`, `word_bounce`, `shake`, `wobble` et `rubber_band`. Le stockage
Entrée / Accent / Sortie reste inchangé. Typewriter et Word Bounce génèrent un
atlas de textures dérivé du texte au moment du rendu ; cet atlas est un cache
reproductible et ne fait donc pas partie du fichier projet. Les anciens projets
restent visuellement inchangés.

Depuis V0.4.7.6.1, un titre utilisant Inter, Manrope, Oswald, Playfair Display,
Lora, Space Grotesk, Archivo Black ou JetBrains Mono ajoute le marqueur
`bundled_title_fonts_v1`. Les noms de familles restent stockés normalement dans
le style ; le marqueur empêche seulement une version sans le pack embarqué de
réenregistrer le projet avec une police de substitution.

Le contrat machine lisible se trouve dans `contracts/project-v2.schema.json`.
