"""Relecture du montage par Claude (V0.18.3).

Clément sur le Reel monté par Claude : « pas assez dynamique ». Claude, sur son
propre travail : « la première version avait trop de sons et d'effets répétés »,
« le ralenti est tombé au mauvais endroit », « j'ai écarté de nombreux rushs
sans les regarder ». Rien ne lui montrait ces défauts avant de rendre la main.

``review_edit`` lit la timeline comme un monteur relit son montage : longueur
des plans, passages où rien ne se passe, effets et sons répétés, bandes noires,
plans sans couleur, rushs et photos pas utilisés ou pas regardés, accroche,
musique, sous-titres. Chaque problème a un temps et la façon de le corriger.
"""

from __future__ import annotations

from collections import Counter

from cuvio.claude_connector.tools import seconds

# Par style : plan le plus long toléré, passage sans événement toléré (s).
LIMITS = {
    "vlog_fun": {"plan_max": 8.0, "calme_max": 5.0, "plan_moyen": (2.0, 5.0)},
    "short_viral": {"plan_max": 3.5, "calme_max": 2.5, "plan_moyen": (0.8, 2.5)},
    "cinematique": {"plan_max": 10.0, "calme_max": 9.0, "plan_moyen": (2.5, 7.0)},
    "tuto": {"plan_max": 15.0, "calme_max": 10.0, "plan_moyen": (3.0, 10.0)},
    # V0.18.9 : nouveaux styles de montage.
    "reaction_commentaire": {"plan_max": 6.0, "calme_max": 4.0, "plan_moyen": (1.5, 4.0)},
    "storytime": {"plan_max": 9.0, "calme_max": 6.0, "plan_moyen": (3.0, 6.0)},
    "podcast_interview": {"plan_max": 20.0, "calme_max": 14.0, "plan_moyen": (4.0, 12.0)},
    "documentaire": {"plan_max": 12.0, "calme_max": 9.0, "plan_moyen": (3.0, 8.0)},
    "clip_musical": {"plan_max": 5.0, "calme_max": 4.0, "plan_moyen": (0.5, 3.0)},
    "meme_humour": {"plan_max": 3.0, "calme_max": 2.5, "plan_moyen": (0.6, 2.0)},
    "promo_produit": {"plan_max": 4.0, "calme_max": 3.0, "plan_moyen": (1.0, 3.0)},
    "evenement_souvenir": {"plan_max": 8.0, "calme_max": 7.0, "plan_moyen": (1.5, 4.0)},
    "gaming": {"plan_max": 5.0, "calme_max": 3.5, "plan_moyen": (1.0, 4.0)},
    "actu_explainer": {"plan_max": 6.0, "calme_max": 4.0, "plan_moyen": (2.0, 5.0)},
}


# Ce que chaque style attend (V0.18.9).
NO_ILLUSTRATION = {"cinematique", "clip_musical", "evenement_souvenir", "podcast_interview",
                   "gaming"}
NO_MUSIC_NEEDED = {"tuto", "podcast_interview", "reaction_commentaire"}
SUBTITLES_EXPECTED = {"vlog_fun", "short_viral", "reaction_commentaire", "storytime",
                      "meme_humour", "promo_produit", "actu_explainer"}


def letterboxed(clip, media, width: int, height: int) -> bool:
    """Le plan laisse-t-il des bandes noires (autre format, pas agrandi, pas de
    fond flou ni de détourage) ?"""

    from cuvio.core.transform_geometry import cropped_media_size, fit_fill_scale_percent

    if media is None or not media.has_video or not media.width or not media.height:
        return False
    if any(e.kind in ("fond_flou", "cadre_photo") for e in clip.effects) or clip.subject_mode:
        return False
    w, h = cropped_media_size(media.width, media.height, clip.crop_left_percent,
                              clip.crop_right_percent, clip.crop_top_percent,
                              clip.crop_bottom_percent)
    cover = fit_fill_scale_percent(w, h, width, height, fill=True)
    if cover <= 101.0:
        return False                                   # même format
    scales = [clip.scale_percent]
    for key in clip.property_keyframes.get("scale_percent", []):
        scales.append(float(key.value))
    smallest = min(scales) * max(1.0, float(getattr(clip, "stabilize_zoom", 1.0) or 1.0))
    return smallest < cover - 1.0


def review(editor, style: str = "vlog_fun") -> dict:
    project = editor.project
    timeline = project.timeline
    settings = project.settings
    limits = LIMITS.get(style, LIMITS["vlog_fun"])
    media = project.media
    duration = timeline.duration_us / 1e6
    if duration <= 0:
        return {"note": "Timeline vide."}
    base_track = timeline.video_track_ids[0]
    is_video = timeline.is_video_track
    main = sorted((c for c in timeline.clips if c.track == base_track),
                  key=lambda c: c.timeline_start_us)
    upper = [c for c in timeline.clips if is_video(c.track) and c.track != base_track]
    audio = [c for c in timeline.clips if not is_video(c.track)]
    sounds = [c for c in audio if c.duration_us < 15_000_000]
    music = [c for c in audio if c.duration_us >= 15_000_000]
    problems: list[dict] = []

    def problem(at, what: str, fix: str) -> None:
        problems.append({"temps": None if at is None else round(float(at), 2),
                         "probleme": what, "corriger": fix})

    # -- plans : longueur et trous --------------------------------------------------------
    lengths = [c.duration_us / 1e6 for c in main]
    average = sum(lengths) / len(lengths) if lengths else 0.0
    low, high = limits["plan_moyen"]
    for clip in main:
        length = clip.duration_us / 1e6
        if length > limits["plan_max"]:
            problem(clip.timeline_start_us / 1e6,
                    f"plan de {length:.1f} s (style {style} : {limits['plan_max']:.0f} s max)",
                    "coupe-le (split / cut_ranges sur les mots inutiles), ou anime-le : "
                    "autozoom, animate_clip, speed_effect, un insert / mème au milieu")
    cursor = 0
    for clip in main:
        if clip.timeline_start_us - cursor > 80_000:
            problem(cursor / 1e6, f"trou noir de {(clip.timeline_start_us - cursor) / 1e6:.2f} s "
                    "sur V1", "fix_edit actions=[trous] (ou un plan dessous)")
        cursor = max(cursor, clip.timeline_end_us)

    # -- événements : où il se passe quelque chose ----------------------------------------
    events: list[float] = []
    for clip in main:
        events.append(clip.timeline_start_us / 1e6)
        if clip.speed_percent != 100 or clip.is_freeze_frame:
            events.append(clip.timeline_start_us / 1e6)
    for clip in timeline.clips:
        if not is_video(clip.track):
            continue
        for name, keys in clip.property_keyframes.items():
            if name in ("scale_percent", "position_x", "position_y", "rotation_degrees") \
                    or name.startswith("effect:"):
                for key in keys:
                    events.append((clip.timeline_start_us + int(key.time_us)) / 1e6)
    events += [c.timeline_start_us / 1e6 for c in upper + sounds]
    events += [t.timeline_start_us / 1e6 for t in timeline.title_clips]
    events = sorted(set(round(e, 2) for e in events if 0 <= e <= duration))
    quiet = []
    previous = 0.0
    for at in events + [duration]:
        if at - previous > limits["calme_max"]:
            quiet.append((previous, at))
        previous = max(previous, at)
    for start, end in quiet[:15]:
        problem(start, f"rien ne se passe de {start:.1f} à {end:.1f} s ({end - start:.1f} s : "
                "pas de coupe, zoom, son, titre)",
                "un zoom ou un mouvement (apply_effect, animate_clip), un son, un mot-clé à "
                "l'écran, ou resserre (cut_ranges)")

    # -- accroche --------------------------------------------------------------------------
    hook = [e for e in events if e <= 3.0]
    has_title = any(t.timeline_start_us <= 2_000_000 for t in timeline.title_clips)
    if not has_title or len(hook) < 2:
        problem(0, "accroche faible : peu de choses dans les 3 premières secondes",
                "commence par la phrase / réaction la plus forte, titre-question à 0 s, "
                "zoom + son ; le contexte vient après")

    # -- répétitions -----------------------------------------------------------------------
    recipes = Counter(r for c in timeline.clips for r in c.applied_recipes)
    total = sum(recipes.values())
    for key, count in recipes.items():
        if total >= 5 and count / total > 0.35:
            problem(None, f"effet « {key} » = {count}/{total} effets : répétitif",
                    "varie : punch_in, zoom_rebond, zoom_brutal, secousse, flash, "
                    "animate_clip sur mesure, clip_effects (lueur, grain, fuite de lumière)")
    ordered = sorted(((c.timeline_start_us, r) for c in timeline.clips for r in c.applied_recipes))
    for (at1, r1), (_at2, r2) in zip(ordered, ordered[1:]):
        if r1 == r2:
            problem(at1 / 1e6, f"même effet « {r1} » deux fois d'affilée", "change le second")
    names = Counter(media[c.media_id].filename for c in sounds + upper
                    if c.media_id in media and c.duration_us < 6_000_000)
    for name, count in names.items():
        if count > 2:
            problem(None, f"« {name} » utilisé {count} fois", "un son ou un mème marche une "
                    "fois, deux au plus : search_sounds pour varier")
    minutes = max(0.25, duration / 60)
    if len(sounds) / minutes > 9:
        problem(None, f"{len(sounds)} sons pour {duration:.0f} s : trop chargé",
                "garde ceux qui ponctuent une vraie réaction")

    # -- image : bandes noires, couleur ---------------------------------------------------
    for clip in main + upper:
        if clip.track == base_track and letterboxed(clip, media.get(clip.media_id),
                                                    settings.width, settings.height):
            problem(clip.timeline_start_us / 1e6,
                    f"bandes noires : {media[clip.media_id].filename} n'a pas le format de la "
                    f"séquence ({settings.width}×{settings.height})",
                    "reframe_subject (cadre la personne et la suit), sinon fix_edit "
                    "actions=[bandes_noires]")
    video_main = [c for c in main if c.media_id in media and not media[c.media_id].is_image]
    graded = [c for c in video_main if c.lut_path or c.saturation_percent != 100 or any(
        abs(getattr(c, k)) > 0.01 for k in ("exposure_ev", "contrast_percent",
                                            "vibrance_percent", "temperature_percent",
                                            "shadows_percent", "highlights_percent"))]
    if video_main and len(graded) < len(video_main):
        problem(None, f"couleur : {len(video_main) - len(graded)} plan(s) sans correction",
                "color_grade mode auto puis harmonize (reference_clip_id = le plus beau plan)")

    # -- rushs, photos -----------------------------------------------------------------------
    used = {c.media_id for c in timeline.clips}
    rushes = [m for m in media.values() if m.has_video and not m.is_image and m.is_online
              and m.duration_us > 3_000_000 and m.id not in {c.media_id for c in sounds}]
    unseen = [m.filename for m in rushes if m.id not in editor.viewed and m.id not in used]
    if unseen:
        problem(None, f"{len(unseen)} rush(s) jamais regardés ni utilisés : "
                + ", ".join(unseen[:8]) + ("…" if len(unseen) > 8 else ""),
                "get_media_frames (count 8) sur chacun : un geste, un rire, un beau plan "
                "pour un insert")
    photos = [m.filename for m in media.values() if m.is_image and m.id not in used]
    if photos:
        problem(None, f"{len(photos)} photo(s) pas utilisée(s) : " + ", ".join(photos[:6]),
                "assemble en insert (1-2 s) sur V2 avec animate_clip (Ken Burns) ou "
                "layout_clips preset pip_*")

    # -- V0.18.6 : plans parlés sans rien à voir d'autre ---------------------------------------
    bare = 0
    for clip in main:
        length = clip.duration_us / 1e6
        if length < 6.0 or style in NO_ILLUSTRATION or bare >= 8:
            continue
        covered = any(c.timeline_start_us < clip.timeline_end_us
                      and clip.timeline_start_us < c.timeline_end_us for c in upper)
        if not covered:
            bare += 1
            problem(clip.timeline_start_us / 1e6,
                    f"{length:.0f} s de la même image sans illustration",
                    "montre ce qui est dit : search_visuals + add_visual (2-4 s), un rush "
                    "écarté en insert, ou add_card")
    if not getattr(editor, "listened", False) and audio:
        problem(None, "son pas écouté", "listen_audio (niveaux voix / musique / sons), puis "
                "fix_edit actions=[volumes]")

    # -- son ------------------------------------------------------------------------------
    if not music and style not in NO_MUSIC_NEEDED:
        problem(None, "pas de musique : le rythme repose sur rien",
                "find_files kind=musique (ou demande-lui un mp3), import_media, add_music "
                "duck=true ; puis music_beats pour caler coupes et zooms sur les temps")
    elif music and not any(c.ducked_under_voice for c in music):
        problem(None, "la musique n'est pas baissée sous la voix", "add_music duck=true, ou "
                "run_command audio.duck")
    if not project.subtitles:
        problem(None, "pas de sous-titres", "make_subtitles (style hormozi / creator_impact)")
    elif not project.subtitle_track.burn_in and style in SUBTITLES_EXPECTED:
        problem(None, "sous-titres cachés", "fix_edit actions=[sous_titres]")

    stats = {
        "duree": round(duration, 1), "style": style, "plans_v1": len(main),
        "plan_moyen_s": round(average, 2), "plan_moyen_vise_s": [low, high],
        "evenements_par_minute": round(len(events) / minutes, 1),
        "effets": dict(recipes), "effets_de_pile": sum(len(c.effects) for c in timeline.clips),
        "sons": len(sounds), "incrustations_memes": len(upper),
        "titres": len(timeline.title_clips), "musique": bool(music),
        "transitions": len(getattr(timeline, "transitions", []) or []),
        "sous_titres": len(project.subtitles),
        "rushs_regardes": f"{len([m for m in rushes if m.id in editor.viewed])}/{len(rushes)}",
        "rushs_utilises": f"{len([m for m in rushes if m.id in used])}/{len(rushes)}",
    }
    if average > high:
        problem(None, f"plans de {average:.1f} s en moyenne (visé {low}-{high} s)",
                "resserre : retire les débuts / fins de phrases, coupe plus tôt après les chutes")
    for item in problems:
        item["type"] = category(item["probleme"])
    ignored = editor.ignored_kinds() if hasattr(editor, "ignored_kinds") else set()
    hidden = [p for p in problems if p["type"] in ignored]
    problems = [p for p in problems if p["type"] not in ignored]
    problems.sort(key=lambda p: (p["temps"] is None, p["temps"] or 0))
    verdict = ("Rien de bloquant : regarde quand même get_frame aux moments clés."
               if not problems else
               f"{len(problems)} point(s) à reprendre : corrige-les, puis relance review_edit.")
    result = {"verdict": verdict, "stats": stats, "problemes": problems[:40],
            "verifier_aussi": ["get_frame sur chaque effet de vitesse (la rampe tombe-t-elle "
                               "au bon endroit ?)", "get_frame sur les titres (lisibles, pas "
                               "sur le visage, pas sous les sous-titres)",
                               "le dernier plan : une vraie fin (chute, réaction, titre) ?"]}
    if ignored:
        result["ignores"] = sorted(ignored)
        result["masques"] = len(hidden)
    if problems:
        result["ignorer"] = ("Une remarque voulue (décision prise) : review_edit ignore=[type], "
                             "elle ne reviendra plus. Types : " + ", ".join(sorted(KINDS)))
    return result


# V0.18.8 : chaque remarque a un type ; Claude peut en ignorer pour de bon.
_RULES = (("trou noir", "trous"), ("accroche", "accroche"), ("rien ne se passe", "calme"),
          ("bandes noires", "bandes_noires"), ("son pas écouté", "son"),
          ("musique", "musique"), ("sous-titres", "sous_titres"), ("couleur", "couleur"),
          ("rush", "rushs"), ("photo", "photos"), ("illustration", "illustrations"),
          ("en moyenne", "rythme"), ("plan de", "plans_longs"), ("effet", "effets"),
          ("sons pour", "sons"), ("utilisé", "sons"))
KINDS = sorted({kind for _word, kind in _RULES} | {"titres", "autre"})


def category(text: str) -> str:
    low = str(text).casefold()
    for word, kind in _RULES:
        if word in low:
            return kind
    return "autre"


__all__ = ["KINDS", "LIMITS", "category", "letterboxed", "review", "seconds"]
