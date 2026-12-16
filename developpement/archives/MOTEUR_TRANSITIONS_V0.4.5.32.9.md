# Moteur de transitions V0.4.5.32.9 — Sélection stable

Le catalogue public accepte dix effets natifs : `crossfade`, `soft_dissolve`,
`fade_black`, `fade_white`, les quatre `slide_*`, `push` et
`cinema_shutter`. Les identifiants retirés sont migrés vers `crossfade` au
chargement. Les paquets `.cuttransition` créatifs ne sont plus inclus et leur
installation n'est plus proposée dans le menu Fichier.

Les dix transitions sont composées directement dans le graphe FFmpeg. Aucun
carrier créatif, sprite ou pré-rendu de transition n'est requis. Les
glissements utilisent uniquement des masques directionnels déterministes et
l'obturateur un masque procédural léger.
Le lecteur démarre après une frame vidéo et 40 ms d'audio. Lorsque toutes les
sources ont un proxy de montage, le décodage CPU évite le coût d'initialisation
de `-hwaccel auto` sous Windows.

Une poignée de durée termine désormais ses opérations graphiques avant
d'appeler le contrôleur. La scène peut donc être reconstruite sans réutiliser
un `TransitionGraphicsItem` détruit.
