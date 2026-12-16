# CutDeck V0.23.1 — ChatGPT, et les outils monteur sur les longs rushs

**13 décembre 2026 · retours de Clément sur la V0.23.0**

## Connecteur ChatGPT
CutDeck se pilote aussi depuis l'**application ChatGPT pour ordinateur** (Windows), avec les mêmes outils que Claude : lire le montage, couper, habiller, sons, transitions, best of, recadrage, XML…
- **Pour brancher :** double-clic sur **INSTALLER_CHATGPT.bat**, ou dans CutDeck : **Claude > Installer le connecteur dans ChatGPT…** puis « Brancher ChatGPT ». CutDeck ajoute le serveur « cutdeck » dans la configuration de ChatGPT (`.codex\config.toml`, partagée avec Codex). Une copie de l'ancien fichier est gardée à côté, et les autres serveurs ne sont pas touchés.
- **Ensuite :**
  1. Quitte ChatGPT complètement, puis rouvre-le.
  2. Vérifie dans Paramètres > Serveurs MCP, ou tape `/mcp` dans une conversation.
  3. Dans CutDeck, coche **Claude > Autoriser Claude à piloter CutDeck**. C'est la même case pour ChatGPT.
- ChatGPT demande ta confirmation avant chaque action qui modifie le montage. Les lectures (timeline, image du lecteur…) passent sans question.
- Le bandeau en bas de CutDeck affiche « ● ChatGPT coupe… » quand c'est ChatGPT qui travaille.
- Si le bouton ne suffit pas : Paramètres > Serveurs MCP > Ajouter un serveur, type STDIO. La fenêtre de CutDeck donne la commande et l'argument à copier.
- **Limite :** le site chatgpt.com ne peut pas se brancher sur un logiciel installé sur le PC. Il faut l'application.

## Best of et recadrage : plus de blocage sur un long rush
Avec un rush de 33 minutes dans le montage, le best of restait à 5 % et le recadrage à 0 %. CutDeck décodait tout le fichier image par image, sans rien afficher pendant ce temps.
- **Recadrage automatique :**
  - un plan de plus de 40 s n'est plus décodé en entier : CutDeck saute directement à 160 instants répartis sur le plan, 4 à la fois ;
  - sur un rush de 10 min en 1080p : 15 s au lieu de plusieurs minutes ;
  - la barre avance pendant l'analyse de chaque plan, et Annuler s'arrête tout de suite.
- **Best of automatique :**
  - la barre suit chaque étape : le son du montage (0 → 30 %), les rires, puis l'action à l'image ;
  - pour l'action à l'image, un plan de plus d'une minute est lu par sauts (240 instants au plus) au lieu d'être décodé en entier ;
  - Annuler arrête aussi le rendu du son.

## Importer un projet Premiere Pro (.prproj)
- **Fichier > Importer un projet…** accepte maintenant :
  - les projets CutDeck ;
  - les projets Premiere Pro **.prproj** ;
  - les XML de Premiere et de DaVinci (.xml, .fcpxml).
- **Fichier > Importer un montage Premiere / DaVinci…** accepte aussi les .prproj.
- **Ce que CutDeck reprend d'un .prproj :**
  - la séquence : nom, taille, fréquence d'images ;
  - les plans vidéo et leur son, les pistes audio ;
  - les points d'entrée et de sortie, les vitesses ;
  - l'option « adapter à la taille du cadre ».
- Si le projet a plusieurs séquences, CutDeck demande laquelle importer.
- **Ce qui ne passe pas :** les effets Premiere (position, échelle animée, étalonnage, titres). Pour garder position et échelle, passe plutôt par Fichier > Exporter > Final Cut Pro XML dans Premiere.
- **DaVinci Resolve :** son projet (.drp) est un format fermé. CutDeck explique comment exporter la timeline en « FCP 7 XML » depuis Resolve, puis l'importer.
- Claude et ChatGPT peuvent aussi importer un .prproj, avec l'outil `exchange_xml` (paramètre `sequence` pour choisir la séquence).

## Tests
- 9 nouveaux tests (`test_v0231.py`) :
  - configuration ChatGPT fusionnée sans toucher au reste ;
  - installateur et menu ;
  - nom de l'application qui pilote ;
  - recadrage et action à l'image sur un rush de 4 min, avec la progression et Annuler ;
  - progression du best of ;
  - lecture d'un .prproj, puis import par le menu et par Claude.
