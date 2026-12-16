# CutDeck V0.10.8 — Calques (2) : masques

Une nouvelle section **MASQUES** est en bas de l'onglet Calque (bouton ⧉ dans le coin de la timeline).

**Créer un masque :**
1. Sélectionne un clip vidéo.
2. Clique sur **▭ Rectangle**, **◯ Ellipse** ou **▢ Arrondi**.
3. Dessine la forme sur le clip, dans le lecteur.

Seule la zone dessinée reste visible : on voit la piste du dessous (ou du noir) autour. Le contour du masque s'affiche en pointillés quand le clip est sélectionné :
- orange : zone gardée ;
- rouge : zone retirée.

**Réglages de chaque masque :**
- **Ajouter / Retirer** : un 2ᵉ masque peut agrandir la zone gardée ou y faire un trou. Un premier masque « Retirer » fait un trou dans l'image entière.
- **Inverser** : garde l'extérieur de la forme.
- **Bord doux** : 0 % pour un bord net, jusqu'à 50 % pour un fondu très large.
- **Redessiner** et **✕** pour supprimer.

Le masque suit le clip quand tu le déplaces, l'agrandis ou le tournes, et marche avec l'image dans l'image. 6 masques au maximum par clip. Chaque modification s'annule avec un seul Ctrl+Z, et le lecteur et l'export donnent la même image (vérifié).

Exemples :
- une ellipse à bord doux sur V2 pour un fondu « bulle » ;
- un rectangle « Retirer » pour cacher une zone ;
- une ellipse « Inverser » pour un effet de spot.

À venir dans les calques : fond vert et vidéos transparentes.
