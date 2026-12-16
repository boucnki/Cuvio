# CutDeck V0.10.2 — Rythme, gain de temps et onglet Transitions

**Nouvel onglet Transitions** dans l'inspecteur. La bibliothèque de transitions n'est plus sous les effets.

**Les effets combinés traversent les coupes.** Si l'effet dure plus longtemps que le clip (coupes de silences, montage nerveux), il continue sur les clips suivants de la piste, sans à-coup au passage de la coupe. Le bruitage s'arrête avec le dernier clip touché, avec un court fondu, au lieu de déborder.

**Corrections**
- **Dun dun DUN** : son plus court (1,9 s au lieu de 2,8 s).
- **Dézoom révélation** : l'image se rapproche lentement, puis dézoome d'un coup à la fin, avec un whoosh calé sur le dézoom.

**Nouvelle famille Rythme**
- **Zoom sur les temps** : CutDeck écoute la musique (la piste audio sous la tête de lecture, sinon le son du clip), trouve les temps forts et fait pulser l'image sur chacun, à travers les coupes. Durée auto : 8 s.
- **Glitch** : couleurs décalées, gros pixels, image qui saute par à-coups, grésillement.
- **Stroboscope** : flashs blancs rapides, environ 7 par seconde.

**Gain de temps**
- **Zoom alterné** : un plan sur deux est resserré (115 % en intensité normale), ce qui dynamise les coupes d'un face-caméra. S'applique aux clips sélectionnés, sinon à toute la piste. Les clips déjà animés ne sont pas touchés.
- **Recopier les effets** : les effets du clip sélectionné remplacent ceux des autres clips sélectionnés, sinon de toute la piste. Les intensités animées sont recopiées au même endroit.

Chaque action s'annule d'un seul Ctrl+Z.
