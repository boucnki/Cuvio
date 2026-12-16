# CutDeck V0.23.0 — Pour les monteurs

**13 décembre 2026 · les quatre choix de Clément avant la 1.0**

## Lecture qui démarre tout de suite
Quand le lecteur est à l'arrêt, CutDeck prépare la lecture en avance au bout d'une demi-seconde : le son et les premières images sont déjà décodés et en mémoire. Quand tu appuies sur Lecture (Espace), ça part aussitôt. Avant, CutDeck lançait FFmpeg à ce moment-là, ce qui prenait de 0,4 à 2 s selon les plans.
- La préparation est refaite à chaque saut ou modification. Elle ne coûte rien tant qu'elle attend.
- Mesure sur un rush de test : la lecture démarre en 19 ms au lieu de 600 ms environ.

## Best of automatique (Séquence > Best of automatique…)
CutDeck écoute le montage et garde ses meilleurs passages jusqu'à la durée choisie. Ils restent dans l'ordre et vont dans une **nouvelle séquence** ; l'original reste intact.
- **Ce que CutDeck prend en compte :**
  - l'énergie de la voix et du son ;
  - les rires ;
  - les réactions et les exclamations, quand il y a des sous-titres ;
  - les **marqueurs** que tu as posés ;
  - ce que tu as déjà souligné (effets, sons, titres) ;
  - l'action à l'image.
- **Découpe :** CutDeck coupe dans les silences, jamais au milieu d'une phrase. Un passage trop long est réduit autour de son moment le plus fort.
- **Format :** tu peux le choisir tout de suite (9:16, 1:1, 4:5, 16:9), avec **recadrage automatique** de chaque plan sur son sujet.

## Recadrage automatique (Séquence > Recadrage automatique…)
Une version verticale (ou carrée, 4:5, 16:9) de tout le montage en un clic, dans une nouvelle séquence. Pour chaque plan, CutDeck suit le sujet :
- d'abord le **visage** (le plus grand, sans sauter d'une personne à l'autre) ;
- sinon ce qui **bouge** ;
- sinon le plan reste **centré**.

La caméra bouge en douceur, le visage est placé au tiers haut et il n'y a jamais de bord noir. Un seul Ctrl+Z annule tout.

## Échange avec Premiere Pro et DaVinci Resolve (menu Fichier)
- **Exporter vers Premiere / DaVinci (XML)** : CutDeck écrit le montage en XML « Final Cut Pro 7 ».
  - Dans Premiere : Fichier > Importer.
  - Dans Resolve : Fichier > Importer > Timeline.
  - Ce qui passe : les plans et leur son, les pistes audio, la vitesse, le volume, l'échelle, la position, la rotation, les fondus enchaînés et les marqueurs.
- **Importer un montage Premiere / DaVinci** : ouvre dans une nouvelle séquence le XML de Premiere (Fichier > Exporter > Final Cut Pro XML) ou de Resolve (Fichier > Exporter > Timeline, « FCP 7 XML » ou « FCPXML »). La taille, la fréquence, les plans, les sons, les fondus et les marqueurs sont repris.
- Un média introuvable n'empêche pas l'import : le plan reste dans la séquence, hors ligne, et **Fichier > Retrouver les médias manquants** le reconnecte. Un fichier du même nom rangé à côté du XML est retrouvé tout seul.
- Ce qui ne passe pas d'un logiciel à l'autre (c'est pareil entre Premiere et Resolve) : les titres, les effets, l'étalonnage, et les transitions autres qu'un fondu, qui partent en fondu enchaîné.
- Claude peut aussi le faire, avec l'outil `exchange_xml`.
