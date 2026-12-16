# CutDeck V0.23.3 — Taille des plans importés de Premiere

**15 décembre 2026 · retour de Clément sur la V0.23.2 : « sinon tout est niquel »**

## Plans à la bonne taille
Dans une séquence Premiere en 9:16 de 2160×3840, les plans en 1080×1920 arrivaient à moitié de leur taille, au milieu d'un cadre noir.
- **La cause :** Premiere les agrandissait lui-même au cadre (« Mettre à l'échelle de l'image », ou la préférence « Échelle par défaut des médias »), mais le XML et le projet ne le disent pas. CutDeck les posait donc à leur taille en pixels.
- **Maintenant :** un plan plus petit que la séquence, sans échelle ou à 100 %, remplit le cadre comme dans Premiere. Une échelle choisie à la main (150 %, 50 %…) est toujours respectée.
- L'aller-retour garde la taille : un plan 1080×1920 qui remplit une séquence 2160×3840 repart vers Premiere à 200 %.
- **Pour une séquence déjà importée :** importe-la à nouveau.

## Tests
- 2 nouveaux tests (`test_v0233.py`) :
  - les plans plus petits que la séquence remplissent le cadre, et les échelles manuelles sont gardées ;
  - l'aller-retour XML garde la taille.
