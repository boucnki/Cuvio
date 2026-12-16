# Validation CutDeck V0.4.7.6.2.2

## Défauts corrigés

### Breathing absent à l'export

Le compositeur appliquait un plafond de dimension et de surface recalculé à
chaque image. Sur un titre très agrandi, ce facteur devenait l'inverse exact
de l'échelle animée : l'allocation restait sûre, mais la variation Breathing
était mathématiquement annulée.

Le plafond est désormais calculé une seule fois à partir du pic maximal de
l'animation. Il protège toujours la surface de travail (8192 pixels par axe et
16 millions de pixels), tout en préservant les variations relatives de Pulse,
Breathing, Impact et des autres animations d'échelle.

### Shake trop discret à l'export

L'amplitude par défaut de 12 pixels projet ne représentait plus que 6 pixels
après une réduction 4K vers 1080p, puis devenait difficile à percevoir après
compression H.264. Elle passe à 24 pixels projet, soit environ 12 pixels en
1080p. La courbe reste amortie et revient exactement à la position manuelle.

## Contrôle des exports fournis

Les deux vidéos exportées ont été inspectées flux par flux :

- vidéo H.264 1920 × 1080 à 30 i/s ;
- audio AAC stéréo à 48 kHz ;
- départ vidéo : 0,000 s ;
- départ audio : 0,000 s ;
- durée vidéo : 21,633008 s ;
- durée audio : 21,630000 s ;
- écart de fin : environ 3 ms ;
- empreinte MD5 de l'audio décodé identique dans les deux exports :
  `fba371a3eabfd5126cee133324105156`.

Aucun décalage structurel ni aucune dérive audio/vidéo n'est donc mesurable
dans les fichiers transmis. Le titre, ses animations et la transition ne
modifient pas le chemin audio. Un éventuel défaut de synchronisation déjà
présent dans le média source demanderait toutefois une comparaison directe
avec ce média source.

## Validation

- 137 tests automatisés réussis ;
- 5 tests Qt supplémentaires ignorés uniquement parce que PySide6 n'est pas installé dans
  l'environnement Linux de validation ;
- graphe d'export vérifié avec les valeurs du diagnostic : projet 4K, titre à
  861,3936 %, texture 3226 × 200 et accent sur 50 images ;
- rendu FFmpeg réel : Breathing fait varier la largeur mesurée de 362 à
  380 pixels dans l'échantillon réduit ;
- rendu FFmpeg réel : Shake déplace le centre mesuré sur 11 pixels ;
- aucun changement d'ABI ni de DLL DirectWrite ;
- sélection stable des transitions vidéo inchangée.
