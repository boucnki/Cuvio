# Cuvio V1.9.0 — retouche des sous-titres sans gel, démarrage plus rapide

Diagnostic de Clément après la V1.8.0 : sous-titres complets, lecture fluide (première
image en 15 à 30 ms, sauts en 0,1 s, 30 i/s), export de 66 s en 11 s avec la carte NVIDIA.
Restait surtout ceci :

- **Retouche d'un sous-titre : la fenêtre gelait 0,6 à 2 s à chaque modification**
  (27 blocages relevés, tous dans le remplissage du tableau). Les colonnes « ajustées au
  contenu » remesuraient toute la colonne à chaque cellule. Désormais : mesure suspendue
  pendant le remplissage, cellules existantes réutilisées (seul le texte modifié change),
  une seule mise en page à la fin.
- **Démarrage** : l'installateur et la mise à jour livrent le code Python déjà compilé
  (fichiers .pyc vérifiés par empreinte). Avant, le premier lancement après chaque
  installation ou mise à jour compilait Cuvio et toutes ses bibliothèques.
- **Lecture avec sous-titres** : le ménage du cache d'images de titres (suppression de
  fichiers) ne se fait plus sur le fil de l'interface.
