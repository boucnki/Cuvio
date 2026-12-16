# CutDeck V0.13.3 — Qui parle ?

Troisième livraison de la V0.13 (Voix et parole). Contient aussi les V0.13.0 à V0.13.2, pas encore testées.

**CutDeck reconnaît les personnes qui parlent**, hors ligne, à partir de la transcription :
- fenêtre Sous-titres › **« Qui parle ? »**, puis **« Reconnaître qui parle »** ; ou coche **« Qui parle »** avant de transcrire, la reconnaissance suit toute seule ;
- nombre de personnes **automatique**, ou imposé (1 à 8) si l'automatique en trouve une de trop ou pas assez ;
- un sous-titre ne mélange jamais deux personnes : il est **coupé là où la personne change** ;
- **donne un nom** à chaque personne (« Personne 1 » → « Loulou ») et **choisis sa couleur** ; les noms sont gardés si tu relances la reconnaissance ;
- deux voix reconnues séparément mais qui sont la même personne : **« Même personne que… »** les réunit ;
- **« Colorer les sous-titres par personne »** : chaque réplique prend la couleur de celui qui parle, dans le lecteur et à l'export ;
- fenêtre Sous-titres : nouvelle colonne **« Personne »**, et une liste **« Personne »** pour corriger un ou plusieurs sous-titres choisis (ou en créer une nouvelle) ;
- les sous-titres traduits suivent la personne de la langue d'origine ;
- **Montage par le texte** : le nom de chaque personne s'affiche en début de réplique, et **« Barrer tout ce que dit… »** coupe d'un coup tout ce que dit une personne (pratique pour retirer les questions d'une interview) ;
- chaque action s'annule avec un seul Ctrl+Z.

Comment ça marche : chaque phrase reçoit une « empreinte de voix » calculée par le modèle CAM++ de 3D-Speaker (Alibaba, licence libre Apache-2.0, 28 Mo, fourni avec CutDeck, rien à télécharger). Les empreintes proches sont regroupées : un groupe = une personne. Tout se fait sur le processeur, en quelques secondes pour un vlog.

À savoir : deux personnes qui parlent en même temps, ou une musique forte sous la voix, peuvent tromper la reconnaissance ; corrige alors à la main dans la colonne « Personne ».

760 tests réussis ; banc de parité lecteur/export : 67 scènes sur 67 conformes.
