# CutDeck V0.4.9.2 — corrections après le diagnostic du 5/10

Base : V0.4.9.1, validée par Clément. Seuls les sous-titres sont modifiés.

1. **Transcription plus rapide sur carte graphique** :
   - le traitement par paquets (8 morceaux à la fois, adapté aux 4 Go d'une
     GTX 1650) démarre dès 20 s d'audio quand la carte graphique est
     utilisée, au lieu de 90 s ;
   - au processeur, rien ne change ;
   - mesure précédente : 68 s transcrites en 33 s. À remesurer sous Windows
     (`speed_x_realtime` dans le diagnostic).
2. **Sous-titres après un changement de montage** :
   - bandeau orange quand le son du montage a changé ou que des sous-titres
     dépassent la fin ;
   - bouton **Décaler les sous-titres…** : décalage en secondes appliqué
     aussi aux mots ; ce qui passe avant 0 est supprimé ;
   - bouton **Supprimer les N hors timeline** ;
   - une seule annulation pour chaque action.
3. **Export** : quand la case « Incruster » est décochée parce que la piste
   est masquée ou l'affichage désactivé, la fenêtre le dit en orange.
4. **Diagnostic** :
   - mots comptés comme affichés (« Est-ce que » = 2 mots, au lieu des 3
     morceaux de Whisper) ;
   - « minutés » ou « minutage perdu » pour chaque sous-titre ;
   - marque HORS TIMELINE et nombre de sous-titres après la fin du
     montage ;
   - la transcription est bien journalisée comme synchronisée (la
     signature était enregistrée, mais le journal indiquait false).
5. **Mots par sous-titre sans sous-titres** : le réglage est simplement
   mémorisé, sans faux « Découpage » vide dans l'historique.

## Tests automatiques
- `tests/test_subtitles_v0492.py` (8 tests) :
  - suppression hors timeline et annulation ;
  - décalage avec les mots et coupure à 0 ;
  - boutons de la fenêtre ;
  - réglage sans sous-titres ;
  - journal synchronisé ;
  - message de l'export ;
  - diagnostic ;
  - paquets GPU dès 20 s.
- Suite complète : 253 tests OK.

## À tester sous Windows
1. Transcrire une vidéo de plus de 20 s et comparer la durée avec la
   0.4.9.1.
2. Rogner le début du clip de quelques secondes, puis **Décaler…** avec la
   valeur négative.
3. Raccourcir le montage, puis **Supprimer hors timeline**.
4. Masquer la piste et ouvrir l'export : le message orange doit apparaître.
