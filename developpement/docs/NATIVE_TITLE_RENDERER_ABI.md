# Contrat du moteur natif de titres — ABI 1

V0.4.6.0 a figé l'interface binaire. V0.4.6.1 implémente la mesure DirectWrite
et le rendu transparent Direct2D sans modifier le numéro d'ABI.
La DLL est séparée du compositeur de transitions afin qu'une panne ou une
évolution de l'un ne compromette pas l'autre.

## Propriétés garanties

- API C, appels `cdecl`, structures commençant par `struct_size` ;
- texte et familles de polices fournis en UTF-8 ;
- couleurs sous forme RGBA flottante non prémultipliée dans les requêtes ;
- surface de sortie BGRA8 prémultipliée, mémoire allouée par l'appelant et
  capacité vérifiée avant toute écriture ;
- métriques exprimées en pixels du projet, indépendantes du DPI de l'interface ;
- contexte créé et détruit par la même DLL ;
- aucun objet C++ ne traverse la frontière ABI ;
- numéro d'ABI vérifié lors de la création du contexte ;
- capacités DirectWrite, WARP et WIC/CPU annoncées par bits ;
- contexte attaché au thread sur lequel il a été créé ;
- backend réellement actif consultable avec `cdtr_context_get_backend`.

Le chemin CPU crée une surface WIC PBGRA et impose le moteur logiciel Direct2D.
Le chemin WARP crée une surface BGRA D3D11, la rend avec un contexte Direct2D,
puis la recopie dans la mémoire fournie par l'appelant. Si un rendu WARP échoue,
le contexte libère ses objets D3D et bascule sur WIC/CPU pour les appels suivants.

V0.4.6.6 prend en charge la famille, la taille, la graisse, l'italique,
l'alignement, l'opacité, la couleur, les retours à la ligne, l'interlignage,
le contour, l'ombre floutée et l'arrière-plan arrondi. Les marges d'effets sont
calculées avant l'allocation de la surface et restent symétriques : aucun glyphe
n'est découpé et l'ancre du titre ne se déplace pas lors de l'ajout d'une ombre.
Tous ces effets passent par la même fonction de dessin en WARP et en WIC/CPU.

V0.4.7.6.1 ajoute `font_directory_utf8` à la fin de
`cdtr_context_options`. Une DLL récente peut ainsi construire une collection
DirectWrite privée depuis les polices livrées avec Cuvio ; une requête qui
exige cette collection utilise `CDTR_CONTEXT_REQUIRE_CUSTOM_FONTS`. Le préfixe
historique de la structure et le numéro d’ABI restent inchangés. La capacité
`CDTR_CAP_BUNDLED_FONTS` permet au client de distinguer ce chemin d’une DLL
ancienne. La collection immuable est mise en cache par dossier dans le
processus, tandis que les contextes de rendu restent attachés à leur thread.

## Compilation reproductible

Pré-requis : Windows x64, Visual Studio 2022 avec le composant C++ et CMake
3.25 ou plus récent.

Lancer `BUILD_NATIVE_TITLES.cmd`. Le preset fixe le générateur, l'architecture,
la configuration Release, le runtime statique, les symboles embarqués et les
options MSVC `/Brepro` et `/INCREMENTAL:NO`. Les exports sont figés par le
fichier `.def`.

La compilation exécute ensuite le banc natif CPU/WARP. Il vérifie 32 rendus
strictement identiques par backend, 2 048 rendus prolongés, 128 cycles de vie
de contexte et une croissance de mémoire privée inférieure à 16 Mio après
préchauffage. Deux références PAM transparentes sont générées dans le dossier
de build avec leurs empreintes dans `reference-manifest.json`. La DLL validée est copiée vers
`native/bin/cutdeck_text_renderer.dll`. La compilation Zig de secours produit
également `native/bin/cutdeck_text_renderer_validation.exe`.
