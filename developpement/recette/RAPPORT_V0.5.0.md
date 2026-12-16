# Recette complète des sous-titres — V0.5.0

| Recette | Contenu | Résultat |
|---|---|---|
| Tests unitaires | 342 tests (+ 311 sous-cas) | tous réussis |
| `recette_styles.py all` | 29 styles × 4 formats (1080×1920 30 i/s, 1920×1080 25 i/s, 1280×720 60 i/s, 2160×3840 24 i/s) × 8 cas (normal, SRT sans minutage, éclair, très long, mot très large, mots clés marqués, ponctuation/accents, un seul mot) | 928 cas rendus ; rien hors cadre, aucun trou entre états, ≤ 24 images par sous-titre pour les nouveaux styles. Seul signalement : Creator Impact, rendu de secours Qt (pas DirectWrite), accent d'une majuscule touchant le haut de l'image — sans effet sur le rendu Windows natif |
| `recette_export_lecteur.py` | export vidéo réel comparé image par image au lecteur, 29 styles | identique (écart max 0,07 % de pixels, anticrénelage) |
| `recette_gros_projet.py` | 3 000 sous-titres | recherche par image ≤ 1,5 ms ; préchargement 24 états ≤ 7 ms ; préparation export 2–7 s |
| `recette_fuzz.py` | textes aléatoires (émojis, étoiles, retours à la ligne, minutages faux ou nuls, chevauchements) + styles / positions propres aléatoires, 348 cas | aucune erreur |
| `recette_montage.py` | 300 montages au hasard (≈ 1 800 coupes, déplacements, suppressions, rognages, vitesses, décalages) | chaque mot (10 146 vérifiés) reste sur son son |
| `recette_lecture.py` | lecture temps réel simulée en vertical 4K avec rendu lent (0,3 s par image) juste après un changement de style | 0 image sans sous-titre (Podcast, Bubble, Pile) ; 2ᵉ lecture : tout prêt |
| Diagnostics Windows de Clément (0.4.9.8 → 0.4.9.11) | lecture, export, transcription GPU int8_float16 | aucune erreur ; « pas prêtes à temps » = 0 sur les dernières lectures |
