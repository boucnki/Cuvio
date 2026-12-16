# Recette automatique des sous-titres (V0.4.9.8)

Scripts de vérification lancés avant chaque livraison (hors tests unitaires) :

| Script | Vérifie |
|---|---|
| `recette_styles.py all` | 29 styles × formats (vertical, horizontal, 720p 60 i/s, vertical 4K 24 i/s) × 8 cas (normal, SRT sans minutage, sous-titre éclair, très long, mot très large, mots clés marqués, ponctuation/accents, un seul mot) : rendu de chaque état, rien hors cadre, pas de trou entre états, nombre d'images |
| `recette_export_lecteur.py` | export vidéo réel image par image comparé au lecteur, pour les 29 styles |
| `recette_gros_projet.py` | 3000 sous-titres : recherche par image, préchargement, préparation de l'export |
| `recette_fuzz.py` | textes aléatoires (émojis, apostrophes, étoiles, retours à la ligne, minutages faux ou nuls, sous-titres qui se chevauchent) |
| `recette_lecture.py <style> 2160x3840` | lecture simulée en temps réel dans le lecteur : temps de peinture, images pas prêtes |

Lancement : `PYTHONPATH=src python developpement/recette/<script> …`
| `recette_montage.py` | 300 montages au hasard (couper, déplacer, supprimer, raccorder, rogner, vitesse, décaler) : chaque mot de chaque sous-titre reste sur son son |
