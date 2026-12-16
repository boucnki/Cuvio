# CutDeck V0.18.0.2 — Brancher Claude : deux méthodes

Notes de la V0.18.0.1 : `developpement/versions/NOTES_V0.18.0.1.md`.

## Méthode 1 : double-clic sur INSTALLER_CLAUDE.bat

Il écrit CutDeck dans **tous** les fichiers de configuration de Claude qu'il trouve (installation classique, dossier voisin, version Microsoft Store), sans toucher à tes autres connecteurs, avec une copie de chaque ancien fichier. À la fin, il affiche les fichiers modifiés.

Puis quitte Claude complètement et rouvre-le. Vérifie dans **Claude › Paramètres › Extensions › Serveurs MCP locaux** : `cutdeck` doit apparaître.

## Méthode 2 : glisser CutDeck.mcpb dans Claude

Si la méthode 1 ne montre rien : l'installateur (et le bouton **Fichier .mcpb à glisser** du menu **Claude › Installer le connecteur…**) crée `CutDeck.mcpb` et ouvre son dossier. Glisse ce fichier dans **Claude › Paramètres › Extensions**, à l'endroit « Glisser les fichiers .MCPB ou .DXT ici », puis valide l'installation.

Ne double-clique pas sur le .mcpb (Windows ne sait pas l'ouvrir) et ne l'importe pas dans « Plug-ins ».

## Ensuite

1. Dans CutDeck, **Claude › Autoriser Claude à piloter CutDeck** doit être coché.
2. Ouvre une **nouvelle conversation** dans Claude (les outils ajoutés après le début d'une conversation n'y apparaissent pas toujours).
3. Demande : « Résume mon montage CutDeck. »

Claude lit toujours le montage sans le modifier ; les modifications arrivent en V0.18.1.
