# Validation CutDeck V0.4.7.6.1

Cette itération embarque huit familles libres et garantit leur disponibilité
dans le lecteur, l’export et les aperçus de styles, sans installation système.

## Catalogue

- Inter ;
- Manrope ;
- Oswald ;
- Playfair Display ;
- Lora ;
- Space Grotesk ;
- Archivo Black ;
- JetBrains Mono.

Les douze fichiers TTF variables ou statiques proviennent du dépôt officiel
Google Fonts. Les huit licences SIL Open Font License 1.1 sont livrées dans
`resources/fonts/licenses` et les empreintes SHA-256 sont vérifiées par tests.

## Architecture et compatibilité

- les polices sont enregistrées une seule fois dans la base privée de Qt au
  démarrage de CutDeck ;
- DirectWrite construit une collection personnalisée depuis le même dossier ;
- la collection DirectWrite immuable est mise en cache pour les rendus suivants ;
- l’extension de `cdtr_context_options` est ajoutée en fin de structure et la
  DLL accepte toujours le préfixe ABI 1 historique ;
- une ancienne DLL entraîne un repli Qt uniquement pour un titre utilisant une
  police embarquée ;
- l’absence d’une police système non embarquée produit explicitement Segoe UI ;
- un projet utilisant une famille embarquée déclare
  `bundled_title_fonts_v1`, empêchant une ancienne version de le modifier avec
  une police de substitution invisible.

## Validation automatisée

- intégrité des douze fichiers de police et présence des huit licences ;
- catalogue exact des huit familles ;
- contrat ctypes append-only et capacité native `CDTR_CAP_BUNDLED_FONTS` ;
- repli sélectif ancienne DLL / Qt ;
- négociation projet uniquement lorsqu’une famille embarquée est utilisée ;
- compilation réelle de la DLL et du validateur Windows x64 avec Zig ;
- test d’installation rendu avec Inter au lieu d’un simple test de chargement.

Le validateur matériel CPU/WARP reste à exécuter sous Windows. Le paquet
contient déjà `cutdeck_text_renderer_validation.exe` pour ce contrôle.
