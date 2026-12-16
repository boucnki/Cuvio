# CutDeck V0.10.10.1 — Correctifs : coupes J/L, Inverser, Rembobinage

**Coupes J/L : « Le moteur de lecture a échoué ».** Le son détaché est un fichier vidéo posé sur une piste audio. Sur un montage avec beaucoup de coupes, le lecteur préparait aussi son image, qui ne s'affichait nulle part, et FFmpeg refusait le tout. Le lecteur ignore maintenant l'image des clips posés sur une piste audio. Reproduit chez moi avec un montage coupé en 10 morceaux, puis corrigé.

**Inverser ne faisait rien.** La préparation à l'envers tournait dans un fil de travail et renvoyait son résultat de façon non sûre, d'où le risque qu'il se perde. Elle était aussi très longue sur tes vidéos 4K de téléphone.
- Le résultat revient maintenant toujours dans l'interface. L'avancement s'affiche en bas : « Préparation de la lecture à l'envers… x % ».
- L'encodage passe par la carte NVIDIA (NVENC) si elle répond, sinon par le processeur.
- Seul le passage utilisé est préparé, plus 0,5 s de chaque côté (avant : 2 s).

**Rembobinage sans son.** Le passage qui rembobine était muet. Il garde maintenant son son, à l'envers et accéléré (le vrai bruit de cassette), un peu baissé sous le bruitage.
