# CutDeck V0.18.0 — Claude lit ton montage

Notes de la V0.17.4 : `developpement/versions/NOTES_V0.17.4.md`. La V0.17 est close (sans la recherche Freesound).

## Le principe

Tu parles à Claude dans **Claude Desktop**, et il regarde ce qui est ouvert dans CutDeck. Dans cette première version, **Claude lit, il ne modifie rien** : il voit le montage, l'image et ce qui est dit, et te conseille ou t'explique quoi faire. Les modifications arrivent en V0.18.1.

Tout reste sur ton PC : CutDeck n'écoute que ton propre ordinateur (127.0.0.1), avec un code secret changé à chaque ouverture.

## Installer (une seule fois)

1. Installe **Claude Desktop** (claude.ai/download) et connecte-toi.
2. Dans CutDeck : menu **Claude › Installer le connecteur dans Claude Desktop…**
3. Clique **Installer dans Claude Desktop** et valide dans Claude. Si rien ne s'ouvre : Claude Desktop › Réglages › Extensions › Paramètres avancés › Installer une extension, puis choisis `CutDeck.mcpb` (bouton « Ouvrir le dossier »).
4. **Claude › Autoriser Claude à piloter CutDeck** doit être coché (c'est fait par l'installation, et CutDeck s'en souvient).

En bas à droite de CutDeck, « ● Claude » montre que l'accès est ouvert, et ce que Claude regarde pendant qu'il travaille (« lit la timeline », « regarde l'image »…).

## Ce que Claude voit

- **L'état du projet** : nom, séquences, format, durée, tête de lecture, sélection.
- **La timeline** : clips (média, début, fin, vitesse, volume, effets, fond vert…), titres, transitions, marqueurs.
- **Les médias** du projet, avec ceux qui sont hors ligne.
- **La transcription** : les sous-titres avec leurs temps et qui parle.
- **L'image du lecteur** à n'importe quel moment (la tête de lecture y va).
- **Les commandes** de CutDeck avec leurs raccourcis, pour t'expliquer où cliquer.
- **Les sons et mèmes** de l'onglet Sons.

## À essayer

1. Installe le connecteur, ouvre un projet, puis demande à Claude : « Résume mon montage CutDeck. »
2. « Regarde l'image à 0:30 : le cadrage est bon ? »
3. « Quel son de l'onglet Sons irait quand je dis… ? »
4. Décoche Claude › Autoriser… puis redemande : Claude doit dire que CutDeck ne répond pas.

Dis-moi si l'installation dans Claude Desktop marche du premier coup : c'est la partie que je n'ai pas pu essayer sur un vrai Windows.
