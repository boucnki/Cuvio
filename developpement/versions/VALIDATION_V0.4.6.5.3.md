# Validation CutDeck V0.4.6.5.3 — DLL native de titres

## Binaire livré

- `resources/native/cutdeck_text_renderer.dll`
- Windows PE32+ x86-64
- ABI C : version 1
- build : `cutdeck-text-renderer-0.4.6.5.3-abi1-zig-x64`
- SHA-256 : `d0dd2fd8233e22d5e1dbdbbeb1b9bec1edb3ee9dee678a7e8687df79e3c568c0`

## Contrôles réalisés

- compilation Windows x64 du moteur DirectWrite/Direct2D réussie ;
- compilation de `cutdeck_text_renderer_validation.exe` réussie contre la
  bibliothèque d'import générée ;
- huit symboles ABI exportés sans décoration ;
- imports système présents : `DWrite.dll`, `d2d1.dll`, `d3d11.dll`, `ole32.dll` ;
- détection du binaire par le chemin utilisé par CutDeck ;
- tests Python du contrat natif et de la présence de la DLL ;
- non-régression du schéma projet, des titres, de la lecture et des dix
  transitions stables.

## Validation Windows restante

Le programme de validation CPU/WARP est livré dans les sources et compilé lors
du build, mais il ne peut pas être exécuté dans l'environnement Linux. Sur la
machine Windows cible, lancer `BUILD_NATIVE_TITLES.ps1` permet d'exécuter les
références CPU/WARP, 2 048 rendus de stabilité, les contrôles de mémoire et les
contrôles de handles. Au démarrage de CutDeck, le diagnostic doit indiquer un
`title_runtime.renderer` commençant par `cutdeck-text-renderer` et
`title_runtime.native` égal à `true`.
