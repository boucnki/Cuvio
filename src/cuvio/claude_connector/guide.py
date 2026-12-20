"""Méthode de montage et manuel de Cuvio donnés à Claude (V0.18.3).

V0.18.2 : Claude dérushait bien mais n'habillait pas → méthode par style.
V0.18.3, retour de Clément : « il n'utilise pas le logiciel à plein potentiel »,
le Reel « pas assez dynamique ». Et Claude lui-même : il n'a pas regardé les
rushs, n'a utilisé ni photos ni transitions ni « Autre moment », n'a jamais vu
l'onglet IA, a répété les mêmes sons et effets.

Ici : un vrai savoir-faire de monteur (histoire, accroche, rythme, montage sur
la musique, recettes d'habillage), et le manuel de Cuvio, outil par outil :
ce que fait chaque fonction, quand s'en servir, avec quel outil Claude.
"""

from __future__ import annotations

STYLES = {
    "vlog_fun": {
        "nom": "Vlog fun / YouTube",
        "rythme": "plans de 2 à 5 s ; jamais plus de 5 s sans événement (coupe, zoom, son, "
                  "titre, insert). Resserre chaque phrase : pas de « euh », pas de respiration.",
        "zooms": "6 à 10 par minute, VARIÉS : punch_in sur les phrases fortes, zoom_rebond sur "
                 "une surprise, zoom_dramatique + son sur la tension, autozoom (onglet IA) sur "
                 "les longs plans face caméra, animate_clip pour une poussée lente sur un moment "
                 "d'émotion.",
        "sons": "3 à 5 par minute, jamais deux fois le même : whoosh sur les changements de lieu, "
                "bruitages et mèmes sur les réactions (search_sounds : bruh, vine boom, rire, "
                "ding, record scratch…).",
        "memes_video": "1 à 2 par minute sur les gros moments, 1 à 3 s, pas plus.",
        "titres": "accroche dans les 3 premières secondes (question ou promesse), un titre par "
                  "chapitre / lieu, mots-clés en gros sur les phrases fortes (animation_in pop), "
                  "arret_sur_image + titre sur un moment drôle.",
        "couleur": "color_grade auto (intensity 70), harmonize sur le plus beau plan, puis "
                   "punchy ; clip_effects vignette légère (30) sur les plans de visage.",
        "vitesse": "accélère trajets et attentes (200-400 %), ralenti_dramatique sur UNE action "
                   "(vérifie la rampe avec get_frame).",
        "musique": "entraînante sous tout (add_music duck=true) ; change de musique ou coupe-la "
                   "net sur la chute pour un effet comique.",
        "sous_titres": "hormozi ou creator_impact, mots-clés en couleur (word_effect emphasis).",
        "structure": "accroche (le meilleur moment ou une question) → contexte rapide → "
                     "péripéties par chapitres → moment fort → chute / conclusion → fin nette.",
    },
    "short_viral": {
        "nom": "Short / TikTok / Reels (9:16, < 60 s)",
        "rythme": "plans de 0,8 à 2,5 s, AUCUN silence (remove_silences), accroche à 0 s ; "
                  "un événement toutes les 1,5 à 2,5 s. Coupe au milieu des mots inutiles.",
        "zooms": "zoom_alterne sur tous les plans + un zoom toutes les 2-3 s (punch_in, "
                 "zoom_brutal, zoom_rebond, secousse), varié.",
        "sons": "un son ou une ponctuation à chaque coupe forte (whoosh, pop, mèmes), jamais "
                "deux fois le même.",
        "memes_video": "2 à 4 sur 60 s, très courts (0,8-1,5 s).",
        "titres": "accroche en très gros à 0 s (3-5 mots, question / promesse), mots-clés à "
                  "l'écran, un appel à la fin (« Et toi ? », « Partie 2 ? »).",
        "couleur": "auto puis punchy ; saturation un peu haute.",
        "vitesse": "rien de lent ; accélère tout ce qui traîne ; un seul ralenti pour le climax.",
        "musique": "OBLIGATOIRE, tendance, coupes sur les temps (music_beats), duck=true.",
        "sous_titres": "hormozi (les gens regardent sans le son), position_y_percent 65-70.",
        "structure": "0-2 s : le moment le plus fort ou la question ; 2-25 s : le contenu, "
                     "serré ; dernière seconde : chute ou boucle vers le début.",
    },
    "cinematique": {
        "nom": "Cinématique / voyage",
        "rythme": "plans de 2 à 6 s, coupes sur les temps de la musique (music_beats ou "
                  "music_edit).",
        "zooms": "lents : animate_clip (poussée 100→110 % sur tout le plan), ken_burns sur les "
                 "photos ; stabilize sur les plans tremblés ; pas de punch.",
        "sons": "ambiances et whoosh discrets sur les transitions ; pas de mèmes.",
        "memes_video": "aucun.",
        "titres": "élégants (builtin-editorial-serif, builtin-wide-credits), lieu et date, "
                  "texte derrière le sujet (cutout_subject + behind_subject).",
        "couleur": "auto, harmonize, puis cinema ou un LUT ; clip_effects grain 20, "
                   "fuite_lumiere sur les transitions, bandes_cinema si 16:9.",
        "vitesse": "ralentis sur les beaux mouvements, accéléré (timelapse) des trajets.",
        "musique": "musique porteuse, le montage suit ses parties (music_beats › parties).",
        "sous_titres": "minimal ou aucun.",
        "structure": "ouverture lente → montée → climax sur le drop → retombée → plan final.",
    },
    "tuto": {
        "nom": "Tutoriel / explication",
        "rythme": "retire toutes les hésitations et les silences (remove_silences) ; plans de "
                  "la longueur de la phrase.",
        "zooms": "punch_in léger sur chaque nouvelle étape, zoom sur les détails montrés "
                 "(animate_clip vers le détail).",
        "sons": "ding / pop discret à chaque étape.",
        "memes_video": "un ou deux pour détendre, pas plus.",
        "titres": "« Étape 1… » en lower third (builtin-lower-third), chiffres et noms à l'écran.",
        "couleur": "auto.",
        "vitesse": "accélère les manipulations longues.",
        "musique": "douce, basse (−20 dB), duck=true.",
        "sous_titres": "clean ou documentary.",
        "structure": "résultat final montré d'abord → étapes → récapitulatif.",
    },
    "reaction_commentaire": {
        "nom": "Réaction / commentaire (on découvre un film, une vidéo, un jeu avec quelqu'un)",
        "rythme": "garde les RÉACTIONS (rire, silence gêné, cri, regard caméra) : plans de 1,5 à "
                  "4 s ; coupe tout ce qui explique, garde ce qui se voit sur le visage. Le "
                  "commentaire drôle passe avant l'avis sérieux.",
        "zooms": "zoom_visage / punch_in sur le visage au moment de la réaction, zoom_brutal sur "
                 "une phrase choc, arret_sur_image sur l'expression la plus drôle.",
        "sons": "4 à 6 par minute : rire, ding, vine boom, record scratch, silence + « bruh » "
                "sur un malaise ; mème vidéo sur le gros moment.",
        "memes_video": "2 par minute, 1 à 2 s, juste après la réaction.",
        "titres": "accroche en question (« Elle n'a jamais vu… »), verdict en gros à la fin, "
                  "mot-clé de la blague à l'écran ; extrait du film / de la vidéo en incrustation "
                  "(add_visual incrustation ou assemble track=V2 + layout_clips pip_*).",
        "couleur": "auto, harmonize entre les prises (lumière qui change entre deux plans), "
                   "chaud.",
        "vitesse": "accélère les passages d'explication ; ralenti sur un regard ou un fou rire.",
        "musique": "légère ou aucune ; coupe-la net sur la chute.",
        "sous_titres": "hormozi ou creator_impact, mots-clés en couleur, nom de chaque personne "
                       "si deux voix.",
        "structure": "accroche (la meilleure réaction) → contexte en 1 phrase → réactions dans "
                     "l'ordre du film → moment fort → verdict.",
    },
    "storytime": {
        "nom": "Storytime / anecdote racontée",
        "rythme": "plans de 3 à 6 s, resserre à la phrase (remove_silences) ; on ne s'ennuie "
                  "jamais mais on laisse respirer avant la chute (0,6 s de silence).",
        "zooms": "poussée lente (animate_clip 100→108 %) pendant la montée, punch_in sur le "
                 "retournement, zoom_dramatique sur la chute.",
        "sons": "peu : un son de transition, un vrai silence avant la chute, un effet sur la chute.",
        "memes_video": "un seul, sur la chute.",
        "titres": "accroche qui promet (« Le pire rendez-vous de ma vie »), un titre par "
                  "rebondissement, illustrations (search_visuals) quand un lieu ou un objet est "
                  "nommé.",
        "couleur": "auto, légèrement chaud.",
        "vitesse": "rien de lent sauf la chute.",
        "musique": "basse et tendue qui monte, coupée net sur la chute (duck=true).",
        "sous_titres": "creator_impact ou clean, 1 à 2 lignes.",
        "structure": "accroche (la fin teasée) → contexte → montée en 3 temps → chute → "
                     "épilogue d'une phrase.",
    },
    "podcast_interview": {
        "nom": "Podcast / interview / talk",
        "rythme": "plans de 4 à 12 s, alterner les deux voix ; coupes sur les respirations, "
                  "jamais au milieu d'une idée ; retire euh et silences longs.",
        "zooms": "autozoom léger (105 %) qui alterne, punch_in rare sur la phrase clé.",
        "sons": "aucun ou un jingle d'ouverture.",
        "memes_video": "aucun, ou un seul pour détendre.",
        "titres": "nom et fonction de chaque invité en lower third (builtin-lower-third) à sa "
                  "première prise de parole, titre du sujet, citation forte en gros (add_card "
                  "citation).",
        "couleur": "auto, harmonize les deux caméras ; peau naturelle.",
        "vitesse": "normale.",
        "musique": "très basse sous l'intro et l'outro seulement (−24 dB).",
        "sous_titres": "documentary ou clean, couleur par personne.",
        "structure": "extrait fort en teaser (15 s) → générique → échange par thèmes (add_card "
                     "chapitre + marqueurs) → conclusion.",
    },
    "documentaire": {
        "nom": "Documentaire / reportage",
        "rythme": "plans de 3 à 8 s ; la voix off ou l'interview mène, les images l'illustrent "
                  "(B-roll à chaque phrase).",
        "zooms": "lents (animate_clip, ken_burns sur photos et archives), stabilize.",
        "sons": "ambiances sous les images (search_audio kind=son : rue, vent, foule), pas de "
                "mèmes.",
        "memes_video": "aucun.",
        "titres": "lieu / date / nom à l'écran en discret, intertitres de parties (add_card "
                  "chapitre), chiffres qui défilent (add_card compteur).",
        "couleur": "auto, harmonize, cinema doux ; fidèle au réel.",
        "vitesse": "timelapse pour le temps qui passe ; ralenti pour l'émotion.",
        "musique": "sobre, progressive (search_audio kind=musique), baissée sous la voix.",
        "sous_titres": "documentary.",
        "structure": "scène d'ouverture forte → question → enquête par parties → témoignage "
                     "clé → conclusion ouverte.",
    },
    "clip_musical": {
        "nom": "Clip musical / aftermovie / souvenirs sur une musique",
        "rythme": "coupes SUR les temps (music_edit, music_beats), plans de 0,5 à 3 s qui "
                  "raccourcissent sur les passages forts ; la musique commande.",
        "zooms": "punch_in et flash sur les temps forts, zoom_alterne, balayages (transitions) "
                 "sur les changements de partie.",
        "sons": "aucun bruitage : la musique est le son ; impacts seulement sur le drop.",
        "memes_video": "aucun.",
        "titres": "titre ou date en ouverture, paroles seulement si voulu (Sous-titres › "
                  "Paroles).",
        "couleur": "un look fort et UNIQUE sur tout le clip (cinema, punchy, ou un LUT), "
                   "harmonize.",
        "vitesse": "rampes ralenti → normal sur le drop, accélérés sur les montées.",
        "musique": "plein volume, rushs muets (muted=true) sauf un son d'ambiance bas.",
        "sous_titres": "aucun.",
        "structure": "intro calme → montée → drop sur les meilleures images → retombée → "
                     "dernier plan sur le dernier temps.",
    },
    "meme_humour": {
        "nom": "Humour / sketch / montage mème",
        "rythme": "ULTRA serré : plans de 0,6 à 2 s, chaque pause coupée ; le timing de la "
                  "blague décide ; laisse UN silence avant la chute.",
        "zooms": "zoom_brutal et secousse sur chaque punchline, zoom_visage sur les regards, "
                 "arret_sur_image + titre sur l'expression.",
        "sons": "6 à 10 par minute, TOUS DIFFÉRENTS : vine boom, bruh, record scratch, ding, "
                "rire, sirène, « wasted » ; search_sounds puis search_audio pour varier.",
        "memes_video": "3 à 5 par minute (fond vert, réactions, cartons), 1 à 2 s.",
        "titres": "légendes absurdes (« Moi à 3h du matin »), faux cartons, add_card "
                  "intertitre (« Quelques heures plus tard… »).",
        "couleur": "saturée, contrastée (punchy) ; glitch / VHS sur les moments de chaos.",
        "vitesse": "accélérés comiques (200-400 %), ralenti sur la bêtise, rembobinage.",
        "musique": "morceaux mèmes courts, coupés net à la chute.",
        "sous_titres": "hormozi, mots drôles en couleur, emojis seulement si l'utilisateur en "
                       "veut.",
        "structure": "mise en place en 3 s → escalade → chute → tag final (dernière blague "
                     "après la chute).",
    },
    "promo_produit": {
        "nom": "Pub / présentation de produit / réseaux d'une marque",
        "rythme": "plans de 1 à 3 s, propres et nets ; un bénéfice par plan ; accroche sur le "
                  "problème ou le résultat dans les 2 premières secondes.",
        "zooms": "zooms doux sur les détails du produit (animate_clip), stabilize, pas de "
                 "secousses.",
        "sons": "sobres : whoosh sur les changements, ding sur un bénéfice.",
        "memes_video": "aucun.",
        "titres": "bénéfices en gros et courts (3-5 mots), prix ou offre, appel à l'action "
                  "dans les 3 dernières secondes, logo ; add_card liste pour les points forts, "
                  "compteur pour un chiffre.",
        "couleur": "propre et lumineuse (auto, chaud ou neutre), couleurs de la marque "
                   "respectées.",
        "vitesse": "ralenti sur le geste d'usage, accéléré sur une préparation.",
        "musique": "positive et rythmée, sous la voix, coupes sur les temps.",
        "sous_titres": "hormozi ou clean selon la marque, position_y 65-70.",
        "structure": "problème / promesse → produit en action → 3 bénéfices → preuve (avis, "
                     "chiffre) → appel à l'action.",
    },
    "evenement_souvenir": {
        "nom": "Événement / mariage / anniversaire / soirée",
        "rythme": "plans de 1,5 à 4 s ; garde les émotions (rires, larmes, regards, "
                  "câlins), pas les temps morts ; alterne plans larges, visages, détails.",
        "zooms": "lents, doux (animate_clip), ralentis sur les moments d'émotion, "
                 "arret_sur_image sur un regard.",
        "sons": "ambiance réelle (rires, applaudissements) gardée basse ; pas de mèmes.",
        "memes_video": "aucun, sauf soirée entre amis.",
        "titres": "noms et date en ouverture (élégant), un intertitre par moment fort "
                  "(add_card chapitre), citation d'un discours (add_card citation).",
        "couleur": "chaude, peaux naturelles, harmonize entre toutes les caméras et téléphones.",
        "vitesse": "ralenti sur la danse, l'entrée, le lancer.",
        "musique": "une chanson qui compte, montage sur les temps (music_edit) pour le résumé ; "
                   "discours gardés avec leur son (duck=true).",
        "sous_titres": "aucun, ou clean pour les discours.",
        "structure": "ouverture (lieu, détails) → préparatifs → moments forts dans l'ordre → "
                     "fête → dernier plan émouvant.",
    },
    "gaming": {
        "nom": "Gaming / highlights de jeu",
        "rythme": "plans de 1 à 4 s sur l'action ; coupe l'avant et l'après ; le kill ou la "
                  "victoire arrive vite (accroche à 0 s).",
        "zooms": "punch_in et secousse sur l'action, zoom_brutal sur le moment clé, ralenti "
                 "dramatique sur le clutch, flash.",
        "sons": "4 à 8 par minute : impacts, hitmarker, airhorn, vine boom, bruh sur un raté.",
        "memes_video": "2 à 3 par minute, 1 à 2 s.",
        "titres": "score ou exploit en gros (« 1 vs 4 »), numéros de parties, appel à "
                  "s'abonner ; facecam en incrustation (layout_clips pip_bas_droite).",
        "couleur": "punchy, saturée.",
        "vitesse": "ralenti puis accéléré autour du moment clé (rampes).",
        "musique": "électro / bass, coupes sur les temps, duck=true pour la voix.",
        "sous_titres": "hormozi si on commente, sinon aucun.",
        "structure": "meilleur moment en teaser → parties dans l'ordre croissant d'intensité → "
                     "clutch final → fin sur la réaction.",
    },
    "actu_explainer": {
        "nom": "Explainer / actus / pédagogie rapide",
        "rythme": "plans de 2 à 5 s ; une idée par plan ; une illustration nouvelle toutes les "
                  "3-4 s (search_visuals, cartes) ; zéro silence.",
        "zooms": "punch_in sur le chiffre ou le mot clé, mouvement lent sur les illustrations.",
        "sons": "ding sur un fait, whoosh sur les changements de point ; discrets.",
        "memes_video": "un ou deux pour détendre.",
        "titres": "mot clé en gros à chaque idée, source à l'écran (add_card citation), "
                  "chiffres animés (add_card compteur), liste des points (add_card liste).",
        "couleur": "auto, propre.",
        "vitesse": "normale.",
        "musique": "neutre, rythmée, basse (−22 dB), duck=true.",
        "sous_titres": "hormozi ou creator_impact, mots clés en couleur.",
        "structure": "la question ou le fait surprenant → pourquoi → 3 points → ce que ça "
                     "change → conclusion en une phrase.",
    },
}


METHODE = [
    "0. Lis get_manual (une fois) : tout ce que Cuvio sait faire et avec quel outil. "
    "use_style learn : le rythme, les effets et les sous-titres de l'utilisateur sur ses "
    "projets récents — monte comme lui ; use_style list / apply : ses habillages enregistrés.",
    "1. Regarde TOUT : analyze_rushes, puis pour CHAQUE rush get_rush_analysis ET "
    "get_media_frames (count 8-12). La transcription ne voit ni les gestes, ni les rires "
    "silencieux, ni les beaux plans. Note les photos : ce sont des inserts.",
    "2. Écris le plan du montage avant de toucher la timeline : l'accroche (le meilleur "
    "moment, ou une question), les chapitres, le moment fort, la fin. Dis-le à l'utilisateur "
    "en 5 lignes.",
    "3. Format : choisis-le AVANT d'assembler (assemble format=16:9 / 9:16 sur une séquence "
    "vide ; sinon c'est le format de la majorité des plans) ; les rushs d'un autre format → "
    "reframe_subject (la personne reste au centre), sinon fond_flou. Chaque réponse dit "
    "sequence_active : vérifie que c'est la bonne avant make_version / publish_kit (ou "
    "passe-leur sequence=…).",
    "4. Dérushage : new_sequence + assemble dans l'ordre de l'histoire ; cut_ranges pour les "
    "hésitations ; remove_silences pour tout ce qui parle ; swap_moment si un plan est "
    "faible. Musique : find_files kind=musique si l'utilisateur n'en a pas donné (propose-"
    "lui ce que tu trouves), ou music_edit pour un montage coupé sur les temps.",
    "5. make_subtitles (burn_in=false si le style n'en veut pas) → get_transcript donne les "
    "phrases avec les temps de la TIMELINE : c'est là que tu places zooms, sons, titres.",
    "6. Image : color_grade auto puis harmonize ; stabilize les plans qui tremblent ; "
    "clip_effects pour l'ambiance (vignette, grain, lueur) ; blur_faces si des inconnus.",
    "7. Habillage en lots (un appel par catégorie, items=[…]) : apply_effect et animate_clip "
    "(zooms VARIÉS), add_sound (search_sounds d'abord), add_title, speed_effect, "
    "add_transition aux changements de lieu / temps, inserts de photos et de rushs écartés "
    "sur V2 (assemble track=V2 + layout_clips ou animate_clip).",
    "7b. Illustre ce qui est dit : quand on parle d'un lieu, d'un objet, d'une personne "
    "connue, d'un chiffre → search_visuals (query en anglais, kind photo ou video) puis "
    "add_visual plein_ecran 2-4 s sur la phrase (B-roll) ; add_card pour structurer "
    "(intertitre « Pendant ce temps… », chapitre, liste, compteur, citation).",
    "8. Musique : add_music duck=true (fichier de l'utilisateur, ou search_audio "
    "kind=musique → add_audio as=musique) ; bruitages : search_sounds puis search_audio ; "
    "music_beats → resserre les coupes et pose les gros effets sur les premiers temps.",
    "9. Son : listen_audio (tu ne l'entends pas : c'est ton oreille) → fix_edit "
    "actions=[volumes] → listen_audio de nouveau ; baisse à la main les sons signalés.",
    "10. Boucle de relecture : review_edit → fix_edit (trous, bandes_noires, sous_titres) → "
    "corrige le reste à la main → review_edit ; 3 tours au plus. Une remarque voulue "
    "(décision prise) : review_edit ignore=[type], elle ne revient plus. preview_range sur "
    "chaque effet de vitesse, zoom et visuel (le mouvement), get_frame sur les titres et la fin.",
    "11. Dis à l'utilisateur ce que tu as fait, moment par moment, ce que tu n'as pas pu "
    "faire, et propose : save_project, export_video (lancé directement si l'utilisateur l'a "
    "permis), make_highlights (réel des meilleurs moments, 9:16) ou make_version, "
    "publish_kit sequence=… (titre, description, chapitres, miniature, crédits), "
    "translate_subtitles, manage_sequence pour supprimer les copies en trop.",
]

REGLES = [
    "Un montage qui n'a que des coupes est un dérushage : habille toujours (couleur, zooms, "
    "sons, titres, musique) sauf si l'utilisateur dit le contraire.",
    "Chaque effet a une raison : phrase forte, réaction, rire, chute, changement de lieu, "
    "temps fort de la musique. Pas au hasard.",
    "Varie tout : jamais deux fois le même zoom d'affilée, un même son ou mème une fois "
    "(deux au plus). La surprise fait le fun ; la répétition l'éteint.",
    "Moins mais mieux : 4 effets bien placés battent 12 effets plaqués. Laisse respirer les "
    "moments d'émotion (pas de son par-dessus un rire).",
    "Mèmes et bruitages juste APRÈS la phrase ou la réaction (0,1-0,3 s).",
    "Coupe sur l'action et sur les temps de la musique ; coupe AVANT que l'intérêt tombe.",
    "Coupes J / L (audio_edit) pour les dialogues : la voix du plan suivant arrive avant son "
    "image, c'est plus fluide.",
    "Pas de bandes noires : reframe_subject, fill_frame ou fond_flou.",
    "Les longs plans face caméra : autozoom (zooms doux sur la parole, suit le visage) au "
    "lieu de 10 zooms à la main.",
    "Utilise les photos et les rushs écartés en inserts courts (1-2 s) : ils cassent la "
    "monotonie d'un plan qui parle.",
    "Vérifie ce que tu poses (get_frame) : un ralenti, un titre, un recadrage peuvent tomber "
    "à côté.",
    "Si un outil refuse, lis l'erreur et adapte. Chaque outil = un Ctrl+Z : essaie, regarde, "
    "undo si c'est moins bien.",
    "Après chaque outil, la réponse liste « pas_encore_fait » : traite-le.",
    "Un visuel d'internet illustre une phrase précise (on dit « la tour Eiffel » → on la "
    "voit), 2 à 4 s, jamais au hasard ; dis à l'utilisateur d'où il vient. Préfère tes rushs "
    "quand ils montrent la même chose.",
    "Le son se mesure : listen_audio avant de rendre la main ; voix régulière vers −19 dBFS, "
    "musique 15 dB dessous quand on parle, aucun son qui sature.",
]

RECETTES = {
    "reaction_drole": "punch_in (ou zoom_brutal) sur le visage + mème sonore (vine boom, bruh) "
                      "0,2 s après + mot à l'écran en gros 1 s.",
    "revelation": "arret_sur_image 1 s + zoom_dramatique + son dun_dun_dun + titre "
                  "(animation_accent) ; puis reprise normale.",
    "malaise": "ralenti léger + zoom lent (animate_clip 100→115 %) + silence de la musique "
               "(couper la musique) + son grillon.",
    "changement_de_lieu": "whoosh + transition (glissé, zoom) + titre du lieu en "
                          "lower third + plan large du lieu (insert).",
    "flashback": "clip_effects look_nb_contraste ou sepia + grain + vignette + "
                 "speed_effect rembobinage avant + son rewind.",
    "attente_ennui": "speed_effect vitesse 400 % + musique accélérée ou tic-tac + titre "
                     "« 2 heures plus tard ».",
    "moment_emotion": "pas d'effet bruyant : animate_clip poussée lente, couleur chaude, "
                      "musique douce, sous-titre seul.",
    "accroche": "phrase la plus forte du rush (même si elle vient de la fin) à 0 s + titre "
                "question + zoom ; puis « reprenons depuis le début ».",
    "insert_photo": "assemble la photo sur V2 1,5 s + animate_clip (Ken Burns 100→112 %) ou "
                    "layout_clips preset pip_* avec bordure et coins arrondis.",
    "texte_derriere": "cutout_subject (background original) puis add_title "
                      "behind_subject=true : le titre passe derrière la personne.",
    "fin": "dernière réaction ou chute, titre final ou appel (« abonne-toi », « partie 2 ? »), "
           "musique qui se termine sur un temps fort (fade_out court).",
}


MANUEL = {
    "derushage": {
        "analyze_rushes / get_rush_analysis": "transcription datée, silences, plans, intérêt "
            "image, visages, volume par seconde et pics de son (rires, cris).",
        "get_media_frames": "planche d'images d'un rush : À FAIRE pour chaque rush (gestes, "
            "beaux plans, rires silencieux).",
        "assemble": "pose des passages de rushs (media_id, start, end) bout à bout.",
        "cut_ranges": "retire des passages de la timeline et referme (hésitations, ratés).",
        "remove_silences (onglet IA › Silences)": "trouve les silences de chaque clip et les "
            "retire (action remove) ou les accélère (action speed_up, speed 2-6).",
        "detect_scenes (onglet IA › Détection de scènes)": "coupe un long rush à chaque "
            "changement de plan (vidéos déjà montées, rushs avec plusieurs prises).",
        "swap_moment (clic droit › Autre moment de ce rush)": "garde la place et la durée du "
            "plan, montre un autre moment du rush (ou d'un autre rush : other_rush).",
        "music_edit (Fichier › Nouveau montage sur la musique)": "nouvelle séquence coupée sur "
            "les temps d'une musique avec les meilleurs moments des rushs (visages, sourires, "
            "mouvement) ; pace calme / auto / energique ; ralentis, transitions, titres.",
    },
    "cadrage": {
        "set_format": "16:9, 9:16, 1:1, 4:5 ; reframe=true agrandit chaque plan pour remplir.",
        "reframe_subject (onglet IA › Suivi de sujet)": "suit une personne / un objet (rect vu "
            "sur get_media_frames) et cadre la vidéo dessus : un rush paysage dans un Short "
            "garde la personne au centre. follow_title_ids : des titres suivent le sujet.",
        "auto_zoom (onglet IA › Autozoom)": "zooms doux automatiques pendant la parole, suit le "
            "visage : parfait pour les longs plans face caméra (intensity 8-20).",
        "stabilize (onglet IA › Stabilisation)": "plans tremblés : douce (garde les mouvements "
            "voulus), forte, maximale.",
        "edit_clips": "taille, position (pixels depuis le centre), rotation, opacité, fondus, "
            "fill_frame, couleur précise.",
        "animate_clip": "images-clés taille / position / rotation / opacité avec easing : "
            "poussée lente, travelling, glissé, zoom vers un détail, rotation de 3°.",
        "layout_clips": "image dans l'image (pip_haut_gauche…), écran partagé (duo_cote, "
            "duo_haut_bas, moitie_*), bordure, coins arrondis, mode de fusion, recadrage, miroir.",
        "apply_effect fond_flou / zoom_alterne": "fond flou derrière un plan d'un autre format ; "
            "un plan sur deux plus serré (dynamise une longue prise).",
    },
    "image": {
        "color_grade": "auto (chaque plan corrigé d'après ses images), harmonize (plans "
            "rapprochés d'une référence), presets punchy / chaud / froid / cinema / pastel / "
            "noir_et_blanc, LUT, values précises.",
        "clip_effects (panneau Effets du clip)": "pile d'effets avec intensité fixe ou animée : "
            "vignette, flou, netteté, looks (ciné orange-bleu, chaud, froid, désaturé, pastel, "
            "N&B contrasté), grain, décalage RVB, VHS, tremblement, flou de mouvement, lueur "
            "rêveuse, flash, fuite de lumière, bandes cinéma, cadre photo, zone censurée, voix "
            "sous l'eau. keyframes [[temps, intensité], …] pour animer (flash qui s'éteint, "
            "flou qui se lève).",
        "cutout_subject (onglet IA › Détourage)": "détoure la personne : fond flou (portrait), "
            "fond de couleur, fond transparent (pistes dessous visibles), original (pour un "
            "texte derrière elle). rect pour un objet.",
        "blur_faces (onglet IA › Visages)": "floute les inconnus (who autres = tout le monde "
            "sauf la personne principale).",
    },
    "rythme_et_effets": {
        "apply_effect": "recettes toutes faites (zooms, secousse, flash, glitch, VHS, censure, "
            "zoom_visage, impact…), avec ou sans son, en lot (items).",
        "speed_effect": "ralenti_dramatique, acceleration, deceleration (rampes), "
            "arret_sur_image, rembobinage, inverser, vitesse fixe.",
        "add_transition": "fondu, glissés, zooms, transitions animées (list_effects) sur une "
            "coupe ; il faut de l'image en plus de chaque côté.",
    },
    "texte": {
        "add_title / edit_title": "titres avec styles, animations d'entrée / sortie / accent, "
            "behind_subject ; en lot.",
        "make_subtitles": "transcrit et incruste (29 styles).",
        "make_subtitles sensitive": "voix couverte (film, musique) ou loin du micro : détection "
            "plus sensible ; la réponse liste passages_sans_sous_titres.",
        "edit_subtitles": "corrige le texte (noms propres, fautes), temps, supprime, add "
            "(écrire un sous-titre là où rien n'a été entendu), regroupe "
            "(max_words / max_lines : 1-3 mots par ligne pour un Short), style, position, "
            "word_effect (highlight, karaoke, emphasis, reveal…), to_titles.",
    },
    "son": {
        "search_sounds / add_sound": "pack Cuvio + Ma bibliothèque, sons et mèmes vidéo.",
        "add_music": "musique répétée à la longueur du montage, fondus, baissée sous la voix.",
        "music_beats": "temps, premiers temps des mesures et parties d'une musique, en temps "
            "de la timeline : coupe et pose les effets dessus.",
        "find_files": "cherche des musiques / vidéos / photos sur le PC (Musique, "
            "Téléchargements, Bureau, Documents…).",
        "clean_audio": "voix propre (débruitage, égaliseur, compresseur).",
        "search_audio / add_audio": "bruitages et musiques libres d'internet (Freesound, "
            "Openverse/Jamendo) : titre, mots-clés, durée, licence ; add_audio télécharge "
            "(dossier Sons web, crédit noté) et pose en son ou en musique (répétée, baissée "
            "sous la voix). Tu ne l'entends pas : listen_audio après.",
        "audio_edit": "coupes J / L (le son déborde sur le plan voisin), son détaché.",
    },
    "internet_et_cartes": {
        "search_visuals": "photos et vidéos d'illustration libres de droits (Openverse, "
            "Wikimedia Commons ; Pexels / Pixabay avec une clé gratuite de l'utilisateur) : "
            "planche numérotée des vignettes, licence de chacune.",
        "add_visual": "télécharge (dossier Visuels web, crédit noté), importe et pose : "
            "plein_ecran (B-roll au-dessus, la voix continue), incrustation (coin), fond (V1), "
            "importer ; photo avec mouvement lent.",
        "add_card": "cartes animées : intertitre, chapitre (+ marqueur), liste ligne par ligne, "
            "compteur de chiffres, citation ; fond flou du plan, couleur ou transparent.",
    },
    "publication": {
        "make_version": "copie la séquence (sequence=… pour en choisir une autre que "
            "l'active) au format 9:16 / 1:1 / 4:5 (plans agrandis), keep=[début, fin] pour un "
            "extrait.",
        "make_highlights": "réel automatique : note chaque phrase (réactions, rires, ce que tu "
            "as souligné, image forte) et garde les meilleures jusqu'à duration s, dans une "
            "nouvelle séquence 9:16 ; ou ranges=[[début, fin], …] = tes propres choix.",
        "manage_sequence": "list, rename, delete, duplicate une séquence.",
        "translate_subtitles": "traduis toi-même (texts=[{id, text}]) : nouvelle piste de "
            "langue, mêmes temps.",
        "publish_kit": "fichier titre + description + chapitres + hashtags + crédits, et "
            "miniature (image du montage + texte en gros) que tu vois.",
        "use_style": "Mes styles de l'utilisateur (list, apply, save) et son profil de montage "
            "(learn).",
    },
    "verification": {
        "attention_map": "carte d'ennui : note sur 100 et passages où l'on décroche (blancs, "
            "plans figés, voix plate, hésitations, début lent) ; fix=rouge|tout corrige.",
        "copy_style": "monte comme une vidéo de référence (path) : rythme des plans, pauses, "
            "transitions, couleurs, sous-titres, dans une nouvelle séquence.",
        "get_timeline / get_frame": "lire le montage, voir l'image à un temps donné.",
        "preview_range": "aperçu en mouvement : jusqu'à 12 images serrées d'un passage "
            "(≤ 8 s) + ce qui s'y passe (coupes, effets, titres, sons, paroles).",
        "create_multicam / switch_angle": "plusieurs caméras d'une même scène calées par "
            "le son dans une séquence multicam, puis changements d'angle (cuts=[{time, "
            "angle}]) : la personne qui parle, le plan large pour les échanges. Une seule "
            "vidéo : faux multicam (plan large + serrés par personne).",
        "auto_multicam": "montage multicam automatique : rythme posé / normal / "
            "dynamique, sur les temps de la musique ou selon qui parle (reconnu à la voix, "
            "plan large pendant les rires) ; variant pour une autre version ; puis "
            "retouches avec switch_angle.",
        "expert_review": "expertise de monteur sur un clip / un passage / tout : notes sur "
            "10, causes chiffrées (blancs entre les phrases, plans figés, temps morts, pics "
            "sans ponctuation, accroche), options classées avec le pourquoi et l'appel prêt. "
            "Quand l'utilisateur demande un avis ou comment améliorer.",
        "review_edit": "relecture : plans trop longs, passages morts, répétitions, bandes "
            "noires, couleur, rushs non regardés, photos inutilisées, musique, accroche.",
        "listen_audio": "ton oreille : niveaux réels de la voix, de la musique et des sons, "
            "musique qui couvre la voix, saturation, silences, courbe par seconde.",
        "fix_edit": "corrections automatiques : trous, bandes noires, volumes (d'après "
            "listen_audio), musique sous la voix, sous-titres cachés.",
        "undo / redo": "chaque outil est une étape.",
        "save_project / export_video": "export lancé directement si l'utilisateur l'a "
            "permis (menu Claude), jamais d'écrasement ; sinon il valide la fenêtre.",
    },
    "ce_que_claude_ne_fait_pas": [
        "entendre : listen_audio mesure le son à ta place (niveaux, pas la qualité "
        "d'une musique) ; demande à l'utilisateur s'il aime la musique.",
        "les fenêtres (éditeur de sous-titres, montage par le texte, export) : utilise "
        "edit_subtitles, cut_ranges et export_video à la place.",
    ],
}


def editing_guide(style: str, missing: list[str]) -> dict:
    chosen = STYLES.get(style) or STYLES["vlog_fun"]
    unknown = None if style in STYLES else (
        f"style « {style} » inconnu : vlog_fun utilisé. Choisis dans styles_possibles ; "
        "un projet qui mélange deux genres : prends le principal et emprunte une règle "
        "à l'autre.")
    return {
        "style": chosen,
        "style_demande": style if style in STYLES else None,
        "attention": unknown,
        "styles_possibles": {key: value["nom"] for key, value in STYLES.items()},
        "choisir": "Pas de style donné par l'utilisateur ? Regarde ce qu'il filme et propose le "
                   "plus proche (une phrase), puis monte dedans. use_style learn donne son "
                   "rythme habituel.",
        "methode": METHODE,
        "regles": REGLES,
        "recettes": RECETTES,
        "pas_encore_fait": missing,
    }


def manual(topic: str | None = None) -> dict:
    if topic and topic in MANUEL:
        return {topic: MANUEL[topic]}
    return {"manuel": MANUEL, "recettes": RECETTES,
            "conseil": "get_editing_guide donne la méthode et les quantités selon le style."}
