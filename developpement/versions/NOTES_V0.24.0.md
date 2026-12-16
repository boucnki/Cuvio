# Cuvio V0.24.0 — CutDeck devient Cuvio

**16 décembre 2026 · nouveau nom, nouveau logo**

## Le nouveau nom
Le logiciel s'appelle **Cuvio**. Le logo est un C tranché net en trois, comme un coup de lame de montage : un corps noir et deux lames violettes, avec un point violet au bout du nom (« cuvio. »).
- **Partout :** fenêtre et barre des tâches (icône de Cuvio), boîtes de dialogue, installeur (`INSTALLER_CUVIO.bat`), lanceur (`LANCER_CUVIO.bat`), connecteur Claude et ChatGPT, journaux, exports de projets Premiere et DaVinci, textes d'aide et manuel donné à Claude.
- **Le kit du logo** (SVG, PNG, icône, guide de marque) est livré à part, dans `Cuvio-logo.zip`.

## Rien à refaire
Au premier lancement, Cuvio reprend tout seul ce que CutDeck avait rangé sur le PC :
- **Réglages et dossiers :** préférences, styles, sons et « Ma bibliothèque », modèles de transcription et de traduction, projets récents. Rien n'est écrasé ; les dossiers sont déplacés.
- **Moteur Python partagé :** il reste où il est (un environnement virtuel ne se déplace pas), et l'installeur le réutilise sans rien retélécharger.
- **Anciens projets :** les fichiers `.cutdeck.json` s'ouvrent et s'enregistrent comme avant, sans double extension, et gardent leur dossier de médias. Les nouveaux projets s'enregistrent en `.cuvio.json`.
- **Réglages posés à la main :** les variables `CUTDECK_…` (par exemple les clés Pixabay ou Pexels) fonctionnent toujours ; `CUVIO_…` l'emporte si les deux existent.

## À faire une fois
Relancez `INSTALLER_CLAUDE.bat` (et `INSTALLER_CHATGPT.bat` si vous l'utilisez) : l'entrée « cutdeck » est remplacée par « cuvio » dans la configuration, sans toucher aux autres serveurs. Redémarrez ensuite Claude ou ChatGPT. Si vous aviez installé l'extension `CutDeck.mcpb` dans Claude (Paramètres › Extensions), retirez-la : `INSTALLER_CLAUDE.bat` suffit.

## Ce qui garde l'ancien nom, exprès
Les fichiers de calcul natifs (`cutdeck_text_renderer.dll` et `cutdeck_transition_compositor*.dll`) et leurs fonctions internes : ils sont compilés, et les renommer demanderait de les recompiler. Les identifiants internes des caches d'analyse (`cutdeck-silence-v3…`) aussi, pour ne pas refaire les analyses déjà faites. Aucun de ces noms n'apparaît à l'écran.

## À vérifier avant de publier
Le nom « Cuvio » n'a pas été vérifié dans les registres officiels de marques (INPI, EUIPO, USPTO) ni pour le nom de domaine : à faire avant toute diffusion publique.

## Tests
- 12 nouveaux tests (`test_v0240.py`) :
  - reprise des dossiers (le moteur Python partagé reste en place, rien n'est écrasé, repris une seule fois) ;
  - reprise des réglages ;
  - anciens projets et dossiers de médias ;
  - variables `CUTDECK_…` ;
  - remplacement de l'entrée dans les configs Claude et ChatGPT ;
  - nom du connecteur ;
  - plus aucune trace visible de l'ancien nom dans le code.
