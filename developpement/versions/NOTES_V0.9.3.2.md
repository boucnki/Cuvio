# CutDeck V0.9.3.2 — Lecture plus claire et longues vidéos, finitions

**On voit quand la lecture se prépare**
- Si la lecture met un moment à démarrer (juste après une grosse découpe, ou sur une vidéo 4K), le lecteur affiche « Chargement de la lecture… » avec une barre animée. Rien ne s'affiche si elle démarre tout de suite.
- Une barre « Préparation lecture fluide xx % » apparaît en haut du lecteur pendant que CutDeck crée la copie légère (proxy) d'une vidéo. Tant qu'elle n'est pas finie, la lecture utilise le fichier original : sur une 4K, ça peut saccader un peu. Une fois à 100 %, la lecture est fluide.

**Longues vidéos**
- La découpe des silences accumule de petits arrondis (1 à 2 µs) au fil des coupes, qui empêchaient de regrouper les clips identiques. Une fois regroupés, ton montage de 412 clips passe de 219 à 3 chaînes de traitement, à l'export comme à la lecture.
- L'export de l'espace de travail (ou d'une plage) ne calcule plus tout ce qui précède. Exporter 30 s situées à 7 min d'un montage 4K en 412 clips :
  - avant, l'export s'arrêtait faute de mémoire ;
  - maintenant, il réussit en ~1 Go, avec exactement les mêmes images.
