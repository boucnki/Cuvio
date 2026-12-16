"""Banc de parité lecteur / export (V0.9.0).

Compare, scène par scène, l'image du lecteur (le moteur d'aperçu + les titres
dessinés par Qt, exactement comme à l'écran) et l'image exportée au même
instant. Chaque scène tourne dans son propre processus (fenêtre Cuvio hors
écran).

    python developpement/dev/banc_parite.py                 # scènes de base
    python developpement/dev/banc_parite.py --video MA.mp4  # + scènes IA (visage)
    python developpement/dev/banc_parite.py --scenes plain,title_anim

Les images (aperçu | export, différence x8) et ``rapport.json`` vont dans
``--sortie`` (par défaut ``banc_parite_resultats`` à côté de ce fichier).
Code de sortie 1 si une scène dépasse les seuils.

Seuils (comparaison en 480x270, résolution du lecteur, après un léger flou) :
écart moyen ≤ 3,5 niveaux, décalage ≤ 1 pixel, dominante ≤ 2,5 niveaux, même
image source (code-barre de la mire), taille des titres à ±5 %.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CW, CH = 480, 270

# scène -> (instant en s, source : "mire" ou "video", contrôles particuliers)
SCENES: dict[str, tuple[float, str, tuple[str, ...]]] = {
    "plain": (1.5, "mire", ("frame",)),
    "transform": (1.5, "mire", ("redimensionne",)),
    "zoom_deborde": (1.5, "mire", ("direct_yuv",)),
    "color": (1.5, "mire", ("frame",)),
    "title": (1.5, "mire", ("frame",)),
    "subtitle": (1.5, "mire", ("frame",)),
    "subtitle_words": (1.2, "mire", ("frame",)),
    "crop_flip": (1.5, "mire", ("frame",)),
    "opacity": (1.5, "mire", ()),
    "keyframes": (1.5, "mire", ("redimensionne",)),
    "speed": (1.0, "mire", ("frame",)),
    "fade": (1.0, "mire", ()),
    "title_anim": (1.2, "mire", ("frame", "title_size")),
    "title_anim_rest": (1.7, "mire", ("frame", "title_size")),
    "transition": (2.0, "mire", ("frame",)),
    "lut": (1.5, "mire", ("frame",)),
    "between_frames": (1.2667, "mire", ("frame",)),
    "cuts_gap": (2.5, "mire", ("frame",)),
    "keyframes_trimmed": (1.5, "mire", ("redimensionne",)),
    "keyframes_ease": (1.2, "mire", ("redimensionne",)),
    "cuts_moved": (1.5, "mire", ("frame",)),
    "photo_keyframes": (1.5, "photo", ("redimensionne",)),
    "effects_stack": (1.5, "mire", ()),
    "effects_animated": (1.2, "mire", ()),
    "recipe_moment": (1.6, "mire", ("redimensionne",)),
    "recipe_impact": (1.55, "mire", ("redimensionne",)),
    "recipe_dun": (1.6, "mire", ("redimensionne",)),
    "recipe_zoom_brutal": (1.5, "mire", ("redimensionne",)),
    "recipe_photo": (1.6, "mire", ("redimensionne",)),
    "recipe_glitch": (1.4, "mire", ("redimensionne",)),
    "recipe_strobe": (1.2333, "mire", ()),
    "recipe_dezoom": (1.8, "mire", ("redimensionne",)),
    "recipe_vhs": (1.6, "mire", ()),
    "pro_looks": (1.5, "mire", ()),
    "pro_leak": (1.8, "mire", ()),
    "pro_zoom_point": (1.5, "mire", ("redimensionne",)),
    "pro_zoom_point_anime": (1.6, "mire", ("redimensionne",)),
    "pro_censure": (1.5, "mire", ()),
    "pro_fond_flou": (1.5, "mire", ("redimensionne",)),
    "pro_ken_burns": (1.6, "mire", ("redimensionne",)),
    "recipe_cinema": (2.0, "mire", ("redimensionne",)),
    "recipe_sous_leau": (1.8, "mire", ("redimensionne",)),
    "layer_pip": (1.5, "mire", ("redimensionne",)),
    "layer_duo": (1.5, "mire", ("redimensionne",)),
    "layer_multiply": (1.5, "mire", ("frame",)),
    "layer_overlay": (1.5, "mire", ("frame",)),
    "layer_screen_opacity": (1.5, "mire", ("frame",)),
    "layer_dodge": (1.5, "mire", ("frame", "fusion_forte")),
    "layer_round_full": (1.5, "mire", ("frame",)),
    "mask_ellipse": (1.5, "mire", ("frame",)),
    "mask_combo": (1.5, "mire", ("frame",)),
    "mask_pip": (1.5, "mire", ("redimensionne",)),
    "fond_vert": (1.0, "mire", ("frame",)),
    "fond_vert_effets": (1.0, "mire", ("frame",)),
    "fond_vert_av1": (1.0, "mire", ("frame",)),
    "vitesse_rampe": (1.9, "mire", ("frame",)),
    "lent_fraction": (1.9, "mire", ("frame",)),
    "inverse": (1.0, "mire", ("frame",)),
    "rembobinage": (3.3, "mire", ("redimensionne",)),
    "alpha_webm": (1.0, "mire", ("frame",)),
    "alpha_prores": (1.0, "mire", ("frame",)),
    "alpha_png": (1.0, "mire", ("frame",)),
    "detourage_flou": (1.5, "personne", ()),
    "detourage_couleur": (1.5, "personne", ()),
    "detourage_transparent": (1.5, "mire", ("frame",)),
    "texte_derriere": (1.5, "personne", ()),
    "texte_derriere_objet": (1.5, "personne", ()),
    "subject_frame": (2.0, "video", ()),
    "face_blur": (1.0, "video", ()),
}
# « redimensionne » : image agrandie/réduite (ou tournée) dans le lecteur. Le
# lecteur calcule en 480x270 et arrondit la taille au pixel pair : ±1 pixel
# d'aperçu sur les bords nets de la mire, d'où un écart moyen admis plus grand.
# V0.10.1 : même raison pour le décalage. Un zoom à 126 % donne 604,8 pixels
# d'aperçu, arrondis à 604 : ~0,4 px de centre et 0,8 px de taille, lus comme
# un décalage d'environ 1 px par la corrélation de phase.
# V0.10.7 « fusion_forte » : Densité couleur divise par (1 - clip) et
# amplifie jusqu'à x10 les petits écarts (bruit de compression, bords nets
# moyennés à 480x270 avant ou après la fusion) : seuils relevés pour ce mode.
LIMITS = {"mean_fusion_forte": 5.0, "bias_fusion_forte": 3.5, "mean_redimensionne": 4.5, "mean": 3.5, "shift": 1.0, "shift_redimensionne": 1.25,
          "bias": 2.5, "bias_direct_yuv": 3.0, "title_size": 0.05}
# V0.12.5 « direct_yuv » : un clip zoomé de la piste du bas reste en YUV (sans
# aller-retour RGBA) : gris neutres (avant : léger dominante rouge/bleu) mais
# environ 2 niveaux plus clairs que le lecteur sur les gris sombres.


# --------------------------------------------------------------------------
# Sources générées
# --------------------------------------------------------------------------

def make_mire(path: Path, ffmpeg: str) -> None:
    """4 s 1920x1080 à 30 i/s : dégradé, rampe de gris, pastilles, disque
    mobile et code-barre de l'index d'image (8 blocs en haut)."""

    import numpy as np

    w, h, n = 1920, 1080, 120
    proc = subprocess.Popen(
        [ffmpeg, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
         "-s", f"{w}x{h}", "-r", "30", "-i", "-",
         "-f", "lavfi", "-i", "sine=f=440:d=4",
         "-c:v", "libx264", "-crf", "10", "-pix_fmt", "yuv420p",
         "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
         "-c:a", "aac", "-shortest", str(path)],
        stdin=subprocess.PIPE,
    )
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    base = np.zeros((h, w, 3), np.float32)
    base[..., 0] = 40 + 120 * xx / w
    base[..., 1] = 60 + 100 * yy / h
    base[..., 2] = 140 - 80 * xx / w
    base[700:820, 100:1820] = np.linspace(0, 255, 1720)[None, :, None]
    for i, col in enumerate([(220, 40, 40), (40, 200, 60), (40, 80, 220),
                             (240, 220, 40), (240, 240, 240), (20, 20, 20)]):
        base[860:1000, 100 + i * 290:340 + i * 290] = col
    for f in range(n):
        img = base.copy()
        cx, cy = 400 + f * 10, 400 + 150 * np.sin(f / 12)
        a = np.clip((160 - np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2)) / 20, 0, 1)[..., None]
        img = img * (1 - a) + 250 * a
        for b in range(8):
            img[20:120, 100 + b * 215:300 + b * 215] = 255 if (f >> b) & 1 else 0
        proc.stdin.write(np.clip(img, 0, 255).astype(np.uint8).tobytes())
    proc.stdin.close()
    proc.wait()


def make_greenscreen(path: Path, ffmpeg: str) -> None:
    """V0.10.9 : 2 s de « personne » (ovale) devant un fond vert inégal,
    avec du reflet vert sur les bords."""

    import numpy as np

    w, h = 1920, 1080
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    light = 0.8 + 0.25 * np.exp(-((xx - w * 0.3) ** 2 + (yy - h * 0.4) ** 2) / (2 * 600 ** 2))
    img = np.zeros((h, w, 3), np.float32)
    img[..., 0], img[..., 1], img[..., 2] = 40 * light, 170 * light, 70 * light
    inside = ((xx - w / 2) ** 2 / 330 ** 2 + (yy - h * 0.55) ** 2 / 450 ** 2) < 1
    img[inside] = (200, 150, 120)
    img[inside & (yy < h * 0.3)] = (60, 40, 30)
    proc = subprocess.Popen(
        [ffmpeg, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}",
         "-r", "30", "-i", "-", "-c:v", "libx264", "-crf", "12", "-pix_fmt", "yuv420p",
         str(path)], stdin=subprocess.PIPE)
    frame = np.clip(img, 0, 255).astype(np.uint8).tobytes()
    for _ in range(60):
        proc.stdin.write(frame)
    proc.stdin.close()
    proc.wait()


def make_person(path: Path, ffmpeg: str) -> bool:
    """V0.12.0 : une vraie personne (photo « astronaut » de scikit-image) qui
    traverse l'image, pour le détourage. Absente : scènes ignorées."""

    try:
        import skimage.data

        photo = Path(skimage.data.__file__).parent / "astronaut.png"
    except Exception:  # noqa: BLE001
        return False
    if not photo.exists():
        return False
    subprocess.run(
        [ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=30:d=3",
         "-loop", "1", "-i", str(photo), "-filter_complex",
         "[1:v]scale=640:640,format=rgba[p];[0:v][p]overlay=x='300+t*300':y=440:shortest=1,"
         "format=yuv420p", "-c:v", "libx264", "-crf", "12", "-r", "30", str(path)],
        check=True)
    return True


def make_alpha_assets(work: Path, ffmpeg: str) -> None:
    """V0.10.9 : la même pastille transparente en WebM VP9, ProRes 4444 et PNG."""

    source = ("color=c=0xff8800:s=640x360:r=30:d=2,format=rgba,"
              "geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':"
              "a='255*lt(hypot(X-320,Y-180),150)'")
    jobs = {
        "alpha.webm": ["-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-b:v", "2M"],
        "alpha.mov": ["-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le"],
        "alpha.png": ["-frames:v", "1"],
    }
    for name, options in jobs.items():
        if not (work / name).exists():
            subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", source,
                            *options, str(work / name)], check=True)


def make_lut(path: Path) -> None:
    n = 17
    with path.open("w", encoding="utf-8") as handle:
        handle.write("LUT_3D_SIZE 17\n")
        for b in range(n):
            for g in range(n):
                for r in range(n):
                    rr, gg, bb = r / (n - 1), g / (n - 1), b / (n - 1)
                    handle.write(f"{min(1, rr ** 0.85 * 1.05):.6f} {gg ** 0.95:.6f} "
                                 f"{bb ** 1.15 * 0.9:.6f}\n")


# --------------------------------------------------------------------------
# Une scène (processus fils)
# --------------------------------------------------------------------------

def run_scene(source: str, scene: str, t: float, out: Path, work: Path) -> dict:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    import dataclasses

    import cv2
    import numpy as np
    from PySide6.QtCore import QSettings, Qt
    from PySide6.QtWidgets import QApplication

    app = QApplication([])
    app.setOrganizationName("cuvio-banc-parite")
    app.setApplicationName("banc-parite")
    QSettings().clear()
    from cuvio.ui import main_window as mw

    mw.MainWindow._offer_recovery = lambda self: None

    def wait(cond, ms=90000):
        end = time.time() + ms / 1000
        while time.time() < end and not cond():
            app.processEvents()
            time.sleep(0.01)
        return cond()

    w = mw.MainWindow()
    w.resize(1536, 864)
    w.show()
    c = w.controller
    c.import_media([source])
    wait(lambda: c.project.media)
    mid = next(iter(c.project.media))
    c.add_media_to_timeline(mid)
    wait(lambda: c.project.timeline.clips)
    clip = c.project.timeline.clips[0]
    tus = int(round(t * 1_000_000))
    magenta = {"fill_rgba": [1, 0, 1, 1], "font_size_px": 200, "font_weight": 900}

    def title_anim():
        tid = c.add_title_at("ANIM", 1_000_000, duration_us=2_000_000, style_values=magenta)
        c.set_title_animation(tid, "entry", "pop", 16)

    def subject_frame():
        from cuvio.engines.ai.subject_tracking import source_to_canvas

        p = w.ai_panel
        w.timeline_panel.view.select_clip_ids([clip.id])
        w.playback.seek_timeline(0)
        app.processEvents()
        p.subject_kind.setCurrentIndex(p.subject_kind.findData("object"))
        p.subject_draw.click()
        app.processEvents()
        media, s = c.project.media[mid], c.project.settings
        rect = (0.484, 0.62, 0.354, 0.37)
        a = source_to_canvas(clip, media, s.width, s.height, 0, rect[0], rect[1])
        b = source_to_canvas(clip, media, s.width, s.height, 0, rect[0] + rect[2], rect[1] + rect[3])
        w.monitor.subjectRectDrawn.emit((a[0], a[1], b[0], b[1]))
        app.processEvents()
        p.subject_track.click()
        wait(lambda: w._subject.get("track") is not None, 300000)
        p.subject_zoom.setCurrentIndex(p.subject_zoom.findData(1.5))
        p.subject_frame.click()
        p.subject_show_rect.setChecked(False)
        app.processEvents()

    def face_blur():
        p = w.ai_panel
        w.timeline_panel.view.select_clip_ids([clip.id])
        wait(lambda: p.face_analyze.isEnabled(), 20000)
        p.face_analyze.click()
        wait(lambda: p.face_list.count() > 0, 300000)
        for i in range(p.face_list.count()):
            p.face_list.item(i).setCheckState(Qt.CheckState.Checked)
        p.face_apply.click()
        wait(lambda: c.project.timeline.clips[0].face_blur_key, 300000)

    def subtitles(words: bool):
        from cuvio.core.models.subtitle import SubtitleCue, SubtitleWord

        text = "Bonjour tout le monde ici"
        items = [SubtitleWord(start_us=i * 500_000, end_us=(i + 1) * 500_000, text=x)
                 for i, x in enumerate(text.split())] if words else []
        c.set_subtitles([SubtitleCue(start_us=0, end_us=2_500_000, text=text, words=items)])
        c.set_subtitle_track_settings(
            {"burn_in": True, **({"word_effect": "highlight"} if words else {})})

    def effects_stack():
        for kind, amount in (("sepia", 100.0), ("vignette", 60.0), ("flou", 30.0), ("halo", 50.0)):
            c.add_clip_effect([clip.id], kind)
            effect = c.project.timeline.clips[0].effects[-1]
            c.update_clip_effect(clip.id, effect.id, amount=amount)

    def effects_animated():
        c.add_clip_effect([clip.id], "noir_blanc")
        c.add_clip_effect([clip.id], "pixels")
        for effect in list(c.project.timeline.clips[0].effects):
            c.toggle_property_keyframe(clip.id, effect.property_name, 0, 0.0)
            c.toggle_property_keyframe(clip.id, effect.property_name, 2_000_000, 100.0)

    def recipe_moment():
        w.playback.seek_timeline(1_000_000)
        app.processEvents()
        c.apply_effect_recipe("moment_de_verite", [clip.id], with_sound=False)

    def recipe(key):
        def run():
            w.playback.seek_timeline(1_000_000)
            app.processEvents()
            c.apply_effect_recipe(key, [clip.id], with_sound=False)
        return run

    def add_effect(kind, amount=None, params=None, keys=None):
        def run():
            c.add_clip_effect([clip.id], kind)
            effect = c.project.timeline.clips[0].effects[-1]
            if amount is not None:
                c.update_clip_effect(clip.id, effect.id, amount=amount)
            if params:
                effect.params = dict(params)
            for time_us, value in keys or ():
                c.toggle_property_keyframe(clip.id, effect.property_name, time_us, value)
        return run

    def looks():
        add_effect("look_cine", 80.0)()
        add_effect("look_pastel", 50.0)()

    def fond_flou():
        # Image réduite (comme une vidéo verticale) : le fond flou remplit.
        c.set_clip_transform(clip.id, {"scale_percent": 100.0})
        c.project.settings.width, c.project.settings.height = 1080, 1080
        add_effect("fond_flou", 60.0)()

    def second_layer(flip=True):
        """Deuxième clip (même mire, retournée) sur V2, de 0 à 4 s."""

        c.add_video_track()
        top = max(c.project.timeline.video_track_ids,
                  key=lambda t: c.project.timeline.video_track_number(t) or 0)
        before = {x.id for x in c.project.timeline.clips}
        c.add_media_to_timeline(mid)
        wait(lambda: len(c.project.timeline.clips) > len(before))
        new = next(x for x in c.project.timeline.clips if x.id not in before)
        c.move_clips([new.id], new.id, 0, new_track=top)
        new = c._clip(new.id)
        if flip:
            c.set_clip_flips(new.id, {"flip_horizontal": True, "flip_vertical": True})
        return new

    def layer_blend(mode, opacity=None):
        def run():
            new = second_layer()
            c.set_clip_layer([new.id], {"blend_mode": mode})
            if opacity is not None:
                c.set_clip_transform(new.id, {"opacity_percent": opacity})
        return run

    def layer_pip():
        new = second_layer()
        c.apply_layer_preset([new.id], "pip_haut_droite")

    def layer_duo():
        new = second_layer()
        c.apply_layer_preset([clip.id, new.id], "duo_cote")

    def layer_round_full():
        c.set_clip_layer([clip.id], {"corner_radius_percent": 40.0, "border_percent": 4.0,
                                     "border_color": "#ff8800"})

    def mask_ellipse():
        new = second_layer()
        mid_id = c.add_clip_mask(new.id, "ellipse", (0.2, 0.15, 0.6, 0.7))
        c.update_clip_mask(new.id, mid_id, {"feather_percent": 8.0})

    def mask_combo():
        c.add_clip_mask(clip.id, "rounded", (0.1, 0.1, 0.8, 0.8))
        second = c.add_clip_mask(clip.id, "rect", (0.4, 0.0, 0.2, 1.0))
        c.update_clip_mask(clip.id, second, {"mode": "subtract", "feather_percent": 0.0})
        third = c.add_clip_mask(clip.id, "ellipse", (0.6, 0.55, 0.3, 0.4))
        c.update_clip_mask(clip.id, third, {"mode": "subtract"})

    def extra_layer(name):
        c.add_video_track()
        top = max(c.project.timeline.video_track_ids,
                  key=lambda t: c.project.timeline.video_track_number(t) or 0)
        before_media = set(c.project.media)
        c.import_media([str(work / name)])
        wait(lambda: len(c.project.media) > len(before_media))
        new_mid = next(m for m in c.project.media if m not in before_media)
        before = {x.id for x in c.project.timeline.clips}
        c.add_media_to_timeline(new_mid)
        wait(lambda: len(c.project.timeline.clips) > len(before))
        new = next(x for x in c.project.timeline.clips if x.id not in before)
        c.move_clips([new.id], new.id, 0, new_track=top)
        return c._clip(new.id)

    def fond_vert(effects=False, name="fondvert.mp4"):
        def run():
            new = extra_layer(name)
            w.playback.seek_timeline(1_000_000)
            app.processEvents()
            c.enable_chroma_key([new.id])
            if effects:
                c.add_clip_effect([new.id], "vignette")
                c.add_clip_effect([new.id], "zoom_point")
                effect = c._clip(new.id).effects[-1]
                c.update_clip_effect(new.id, effect.id, amount=50.0)
        return run

    def detourage(mode):
        def run():
            target = clip
            if mode == "transparent":
                target = extra_layer("personne.mp4")
            w.timeline_panel.view.select_clip_ids([target.id])
            app.processEvents()
            p = w.ai_panel
            p.cutout_mode.setCurrentIndex(p.cutout_mode.findData(mode))
            wait(lambda: p.cutout_apply.isEnabled(), 20000)
            p.cutout_apply.click()
            wait(lambda: c._clip(target.id).subject_key, 300000)
            if mode == "couleur":
                c.set_subject_cutout(target.id, {"subject_color": "#2050c0"})
        return run

    def texte_derriere():
        detourage("original")()
        tid = c.add_title_at("DERRIERE", 0, duration_us=3_000_000,
                             style_values={**magenta, "font_size_px": 260})
        c.update_title(tid, {"behind_subject": True, "position_y": 200.0})

    def texte_derriere_objet():
        from cuvio.engines.ai.subject_tracking import source_to_canvas

        w.timeline_panel.view.select_clip_ids([clip.id])
        w.playback.seek_timeline(1_000_000)
        app.processEvents()
        p = w.ai_panel
        p.cutout_mode.setCurrentIndex(p.cutout_mode.findData("original"))
        p.cutout_target.setCurrentIndex(p.cutout_target.findData("objet"))
        wait(lambda: p.cutout_apply.isEnabled(), 20000)
        p.cutout_apply.click()
        app.processEvents()
        media, st = c.project.media[mid], c.project.settings
        # Casque de la photo à 1 s (photo 640 px en x = 600, y = 440).
        x0, y0 = (600 + 0.6 * 640) / 1920, (440 + 0.66 * 640) / 1080
        rect = (x0, y0, 0.36 * 640 / 1920, 1.0 - y0)
        a = source_to_canvas(clip, media, st.width, st.height, 1_000_000, rect[0], rect[1])
        b = source_to_canvas(clip, media, st.width, st.height, 1_000_000,
                             rect[0] + rect[2], rect[1] + rect[3])
        w.monitor.subjectRectDrawn.emit((a[0], a[1], b[0], b[1]))
        wait(lambda: c._clip(clip.id).subject_key, 600000)
        tid = c.add_title_at("DERRIERE", 0, duration_us=3_000_000,
                             style_values={**magenta, "font_size_px": 260})
        c.update_title(tid, {"behind_subject": True, "position_y": 380.0})

    def mask_pip():
        new = second_layer()
        c.apply_layer_preset([new.id], "pip_bas_gauche")
        c.add_clip_mask(new.id, "ellipse", (0.0, 0.0, 1.0, 1.0))

    def vitesse_rampe():
        c.apply_speed_ramp(clip.id, "ralenti_dramatique", 1_500_000)

    def inverse():
        c.reverse_clips([clip.id])
        wait(lambda: any(m.reverse_of for m in c.project.media.values()), 120000)
        wait(lambda: c.project.timeline.clips[0].media_id != mid, 5000)

    def rembobinage():
        w.playback.seek_timeline(3_000_000)
        app.processEvents()
        count = len(c.project.timeline.clips)
        c.apply_rewind_effect(clip.id, 2.0)
        wait(lambda: len(c.project.timeline.clips) > count + 1, 120000)

    actions = {
        "vitesse_rampe": vitesse_rampe,
        "lent_fraction": lambda: (c.trim_start(clip.id, 1_493_333), c.move_clip(clip.id, 1_733_333),
                                  c.set_clip_speed(clip.id, 25.0)),
        "inverse": inverse,
        "rembobinage": rembobinage,
        "fond_vert": fond_vert(),
        "fond_vert_effets": fond_vert(True),
        "fond_vert_av1": fond_vert(name="fondvert_av1.mp4"),
        "alpha_webm": lambda: extra_layer("alpha.webm"),
        "alpha_prores": lambda: extra_layer("alpha.mov"),
        "alpha_png": lambda: extra_layer("alpha.png"),
        "mask_ellipse": mask_ellipse,
        "mask_combo": mask_combo,
        "mask_pip": mask_pip,
        "layer_pip": layer_pip,
        "layer_duo": layer_duo,
        "layer_multiply": layer_blend("multiply"),
        "layer_overlay": layer_blend("overlay"),
        "layer_screen_opacity": layer_blend("screen", 60.0),
        "layer_dodge": layer_blend("color_dodge"),
        "layer_round_full": layer_round_full,
        "pro_looks": looks,
        "pro_leak": add_effect("fuite_lumiere", 90.0),
        "pro_zoom_point": add_effect("zoom_point", 60.0, {"cx": 0.3, "cy": 0.35}),
        "pro_zoom_point_anime": add_effect(
            "zoom_point", None, {"cx": 0.7, "cy": 0.6},
            [(0, 0.0), (2_000_000, 100.0)]),
        "pro_censure": add_effect("censure_zone", 100.0,
                                  {"x": 0.3, "y": 0.2, "w": 0.3, "h": 0.4}),
        "pro_fond_flou": fond_flou,
        "pro_ken_burns": recipe("ken_burns"),
        "recipe_impact": recipe("impact"),
        "recipe_dun": recipe("dun_dun_dun"),
        "recipe_zoom_brutal": recipe("zoom_brutal"),
        "recipe_photo": recipe("photo_souvenir"),
        "recipe_glitch": recipe("glitch"),
        "recipe_strobe": recipe("stroboscope"),
        "recipe_dezoom": recipe("dezoom"),
        "recipe_vhs": recipe("vhs"),
        "recipe_cinema": recipe("cinema"),
        "recipe_sous_leau": recipe("sous_leau"),
        "effects_stack": effects_stack,
        "effects_animated": effects_animated,
        "recipe_moment": recipe_moment,
        "plain": lambda: None,
        "between_frames": lambda: None,
        # V0.12.4 : clip zoomé qui déborde (seule la partie visible est agrandie).
        "zoom_deborde": lambda: c.set_clip_transform(clip.id, {
            "position_x": 260.0, "position_y": -90.0, "scale_percent": 230.0}),
        "transform": lambda: c.set_clip_transform(clip.id, {
            "position_x": 300.0, "position_y": -150.0, "scale_percent": 60.0,
            "rotation_degrees": 12.0}),
        "color": lambda: c.commit_clip_color(clip.id, {
            "exposure_ev": 0.5, "contrast_percent": 30.0, "saturation_percent": 140.0,
            "temperature_percent": 40.0}),
        "title": lambda: c.add_title_at(
            "PARITE", 0, position_x=-300.0, position_y=-250.0, duration_us=3_000_000,
            style_values={"fill_rgba": [1, 0.85, 0, 1], "font_size_px": 160, "font_weight": 900}),
        "subtitle": lambda: subtitles(False),
        "subtitle_words": lambda: subtitles(True),
        "crop_flip": lambda: (c.set_clip_crop(clip.id, {"crop_left_percent": 10.0,
                                                        "crop_top_percent": 15.0}),
                              c.set_clip_flips(clip.id, {"flip_horizontal": True})),
        "opacity": lambda: c.set_clip_transform(clip.id, {"opacity_percent": 50.0}),
        "keyframes": lambda: (
            c.add_transform_keyframe(clip.id, 0, {"position_x": -400.0, "scale_percent": 50.0}),
            c.add_transform_keyframe(clip.id, 3_000_000, {"position_x": 400.0,
                                                          "scale_percent": 120.0})),
        "photo_keyframes": lambda: (
            c.add_transform_keyframe(clip.id, 0, {"position_x": -300.0, "scale_percent": 60.0}),
            c.add_transform_keyframe(clip.id, 3_000_000, {"position_x": 300.0,
                                                          "scale_percent": 110.0})),
        "cuts_gap": lambda: (c.split_at(1_000_000, [clip.id]), c.split_at(2_000_000, None),
                             c.delete_clips([sorted(c.project.timeline.clips,
                                                    key=lambda x: x.timeline_start_us)[1].id])),
        "cuts_moved": lambda: (c.split_at(1_000_000, [clip.id]), c.split_at(3_000_000, None),
                               c.delete_clips([sorted(c.project.timeline.clips,
                                                      key=lambda x: x.timeline_start_us)[1].id],
                                              ripple=True)),
        "keyframes_trimmed": lambda: (
            c.add_transform_keyframe(clip.id, 0, {"position_x": -400.0, "scale_percent": 50.0}),
            c.add_transform_keyframe(clip.id, 3_000_000, {"position_x": 400.0,
                                                          "scale_percent": 120.0}),
            c.trim_start(clip.id, 2_000_000), c.trim_start(clip.id, 1_000_000)),
        "keyframes_ease": lambda: (
            c.add_transform_keyframe(clip.id, 0, {"position_x": -400.0, "scale_percent": 50.0}),
            c.add_transform_keyframe(clip.id, 3_000_000, {"position_x": 400.0,
                                                          "scale_percent": 120.0}),
            c.set_property_keyframe_interpolation(clip.id, "position_x", 0, "ease_out:90"),
            c.set_property_keyframe_interpolation(clip.id, "scale_percent", 0, "ease_in:90")),
        "speed": lambda: c.set_clip_speed(clip.id, 200.0),
        "fade": lambda: c.set_clip_fades(clip.id, {"video_fade_in_us": 2_000_000}),
        "title_anim": title_anim,
        "title_anim_rest": title_anim,
        "transition": lambda: (c.split_at(2_000_000, [clip.id]),
                               c.add_transition("crossfade", 1_000_000, 2_000_000)),
        "lut": lambda: c.import_clip_lut(clip.id, str(work / "chaud.cube")),
        "subject_frame": subject_frame,
        "face_blur": face_blur,
        "detourage_flou": detourage("flou"),
        "detourage_couleur": detourage("couleur"),
        "detourage_transparent": detourage("transparent"),
        "texte_derriere": texte_derriere,
        "texte_derriere_objet": texte_derriere_objet,
    }
    actions[scene]()
    app.processEvents()
    w.timeline_panel.view.select_clip_ids([])
    w.monitor.video_canvas.set_guides_enabled(False)

    frames: list[float] = []
    w.playback.frameReady.connect(lambda *args: frames.append(time.time()))
    w.playback.seek_timeline(tus)
    wait(lambda: frames, 30000)
    last = time.time()
    while time.time() - last < 1.5:  # une image fixe peut être remplacée
        count = len(frames)
        app.processEvents()
        time.sleep(0.05)
        if len(frames) != count:
            last = time.time()
    position = w.playback.timeline_position_us
    preview_png = out / f"{scene}_lecteur.png"
    w.monitor.video_canvas.render_program_image(CW, CH).save(str(preview_png))

    # V0.11.1 : la même image, servie par la rafale (images calculées
    # d'un seul passage autour de la tête), doit être identique à l'image
    # fixe calculée seule.
    rafale = _rafale_check(w, app, wait, position, preview_png, out, scene)

    from cuvio.engines import export_presets as ep
    from cuvio.engines.export_engine import ExportEngine

    cpu = {name: name for name in ("libx264", "aac")}
    cpu.update(h264_hw=None, hevc_hw=None)
    settings = ep.build_export_settings(c.project, ep.ExportChoice(), cpu)
    frame_us = round(1_000_000 * settings.fps_denominator / settings.fps_numerator)
    # L'export démarre à la position réelle de la tête de lecture.
    settings = dataclasses.replace(settings, crf=1, range_start_us=position,
                                   range_end_us=position + 4 * frame_us)
    mp4 = out / f"{scene}_export.mp4"
    ExportEngine().export(c.project, mp4, settings=settings)
    export_png = out / f"{scene}_export.png"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(mp4), "-frames:v", "1", "-vf",
         f"scale={CW}:{CH}:flags=area+accurate_rnd+full_chroma_int", str(export_png)],
        check=True,
    )
    mp4.unlink(missing_ok=True)

    a = cv2.imread(str(preview_png))[:, :, ::-1].astype(np.float32)
    b = cv2.imread(str(export_png))[:, :, ::-1].astype(np.float32)

    def frame_index(img):
        bits = 0
        for k in range(8):
            x, y = int((200 + k * 215) / 1920 * CW), int(70 / 1080 * CH)
            if img[y, x].mean() > 127:
                bits |= 1 << k
        return bits

    def magenta_width(img):
        m = (img[..., 0] > 150) & (img[..., 2] > 150) & (img[..., 1] < 110)
        xs = np.nonzero(m)[1]
        return int(xs.max() - xs.min()) if len(xs) else 0

    ab, bb = cv2.GaussianBlur(a, (0, 0), 1.0), cv2.GaussianBlur(b, (0, 0), 1.0)
    diff = np.abs(ab - bb).max(axis=2)
    mse = float(((ab - bb) ** 2).mean())
    shift, _ = cv2.phaseCorrelate(cv2.cvtColor(a, cv2.COLOR_RGB2GRAY),
                                  cv2.cvtColor(b, cv2.COLOR_RGB2GRAY))
    cv2.imwrite(str(out / f"{scene}_comparaison.png"), np.vstack([
        np.hstack([a[:, :, ::-1], b[:, :, ::-1]]),
        np.hstack([np.repeat(np.clip(diff * 8, 0, 255)[..., None], 3, 2), np.zeros_like(a)]),
    ]).astype(np.uint8))
    return {
        "scene": scene, "t": t, "position_us": position,
        "psnr": 99.0 if mse == 0 else round(float(10 * np.log10(255 ** 2 / mse)), 2),
        "mean": round(float(diff.mean()), 2),
        "p99": round(float(np.percentile(diff, 99)), 1),
        "shift_px": [round(float(shift[0]), 2), round(float(shift[1]), 2)],
        "rgb_bias": [round(float(x), 2) for x in (a - b).reshape(-1, 3).mean(0)],
        "frame": [frame_index(a), frame_index(b)],
        "title_width": [magenta_width(a), magenta_width(b)],
        "rafale": rafale,
    }


def _rafale_check(w, app, wait, position: int, still_png: Path, out: Path, scene: str) -> dict:
    import cv2
    import numpy as np

    from cuvio.core.timecode import frame_index_at, frame_start_us

    eng = w.playback
    if not hasattr(eng, "_frame_memory"):
        return {}
    settings = eng.project.settings
    num, den = settings.fps_numerator, settings.fps_denominator
    index = frame_index_at(position, num, den)
    eng._frame_memory.clear()
    shown: list[float] = []
    eng.frameReady.connect(lambda *args: shown.append(time.time()))
    eng.seek_timeline(frame_start_us(max(0, index - 3), num, den))
    wait(lambda: shown, 30000)
    # Attendre la rafale (180 ms d'inactivité, puis un passage FFmpeg).
    time.sleep(0.05)
    wait(lambda: eng._burst_worker is not None or not eng._burst_timer.isActive(), 5000)
    wait(lambda: eng._burst_worker is None and not eng._burst_timer.isActive(), 60000)
    signature = eng._render_signature(eng.project.to_dict())
    cached = eng._frame_memory.contains(signature, position)
    count = len(shown)
    eng.seek_timeline(position)
    wait(lambda: len(shown) > count, 30000)
    for _ in range(20):
        app.processEvents()
    png = out / f"{scene}_rafale.png"
    CW_, CH_ = cv2.imread(str(still_png)).shape[1], cv2.imread(str(still_png)).shape[0]
    w.monitor.video_canvas.render_program_image(CW_, CH_).save(str(png))
    a = cv2.imread(str(still_png)).astype(np.float32)
    b = cv2.imread(str(png)).astype(np.float32)
    diff = np.abs(a - b).max(axis=2)
    return {
        "depuis_memoire": bool(cached),
        "ecart_max": round(float(diff.max()), 1),
        "ecart_moyen": round(float(diff.mean()), 3),
    }


def verdict(result: dict, checks: tuple[str, ...]) -> list[str]:
    problems = []
    limit = LIMITS["mean_redimensionne"] if "redimensionne" in checks else LIMITS["mean"]
    if "fusion_forte" in checks:
        limit = LIMITS["mean_fusion_forte"]
    if result["mean"] > limit:
        problems.append(f"écart moyen {result['mean']}")
    shift_limit = (
        LIMITS["shift_redimensionne"] if "redimensionne" in checks else LIMITS["shift"]
    )
    if max(abs(v) for v in result["shift_px"]) > shift_limit:
        problems.append(f"décalage {result['shift_px']}")
    bias_limit = LIMITS["bias"]
    if "fusion_forte" in checks:
        bias_limit = LIMITS["bias_fusion_forte"]
    elif "direct_yuv" in checks:
        bias_limit = LIMITS["bias_direct_yuv"]
    if max(abs(v) for v in result["rgb_bias"]) > bias_limit:
        problems.append(f"dominante {result['rgb_bias']}")
    if "frame" in checks and result["frame"][0] != result["frame"][1]:
        problems.append(f"image {result['frame'][0]} au lecteur, {result['frame'][1]} à l'export")
    rafale = result.get("rafale") or {}
    if rafale:
        if not rafale.get("depuis_memoire"):
            problems.append("image absente de la rafale")
        elif rafale.get("ecart_moyen", 0) > 0.5 or rafale.get("ecart_max", 0) > 24:
            problems.append(f"rafale différente de l'image fixe {rafale}")
    if "title_size" in checks:
        pw, ew = result["title_width"]
        if not pw or abs(ew - pw) > LIMITS["title_size"] * pw:
            problems.append(f"taille du titre {pw} / {ew}")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scenes", default="")
    parser.add_argument("--video", default="", help="vidéo avec un visage et une main")
    parser.add_argument("--sortie", default=str(HERE / "banc_parite_resultats"))
    parser.add_argument("--une-scene", default="", help=argparse.SUPPRESS)
    parser.add_argument("--source", default="", help=argparse.SUPPRESS)
    parser.add_argument("--t", type=float, default=0.0, help=argparse.SUPPRESS)
    args = parser.parse_args()
    out = Path(args.sortie)
    out.mkdir(parents=True, exist_ok=True)
    work = out / "_sources"
    work.mkdir(exist_ok=True)

    if args.une_scene:
        result = run_scene(args.source, args.une_scene, args.t, out, work)
        print("RESULTAT " + json.dumps(result), flush=True)
        os._exit(0)

    from cuvio.infrastructure.ffmpeg_tools import FFmpegTools

    ffmpeg = FFmpegTools.locate().ffmpeg
    mire = work / "mire.mp4"
    if not mire.exists():
        make_mire(mire, ffmpeg)
    make_lut(work / "chaud.cube")
    if not (work / "fondvert.mp4").exists():
        make_greenscreen(work / "fondvert.mp4", ffmpeg)
    make_alpha_assets(work, ffmpeg)
    if not (work / "fondvert_av1.mp4").exists():
        # V0.10.9.1 : vidéo YouTube récente = AV1 (pas de décodage NVIDIA).
        subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(work / "fondvert.mp4"),
                        "-c:v", "libsvtav1", "-crf", "30", str(work / "fondvert_av1.mp4")],
                       check=True)
    photo = work / "photo.png"
    if not photo.exists():
        subprocess.run([ffmpeg, "-v", "error", "-y", "-ss", "1", "-i", str(mire),
                        "-frames:v", "1", str(photo)], check=True)
    has_person = (work / "personne.mp4").exists() or make_person(work / "personne.mp4", ffmpeg)
    names = [n for n in (args.scenes.split(",") if args.scenes else SCENES) if n]
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src") + os.pathsep + os.environ.get("PYTHONPATH", ""))
    report, failures = [], 0
    for name in names:
        t, kind, checks = SCENES[name]
        if kind == "video" and not args.video:
            print(f"{name:16s} ignorée (--video absent)")
            continue
        if (kind == "personne" or name == "detourage_transparent") and not has_person:
            print(f"{name:16s} ignorée (scikit-image absent)")
            continue
        source = {"video": args.video, "photo": str(photo),
                  "personne": str(work / "personne.mp4")}.get(kind, str(mire))
        started = time.time()
        proc = subprocess.run(
            [sys.executable, __file__, "--une-scene", name, "--source", source,
             "--t", str(t), "--sortie", str(out)],
            capture_output=True, text=True, env=env, timeout=900,
        )
        line = next((x for x in proc.stdout.splitlines() if x.startswith("RESULTAT ")), "")
        if not line:
            failures += 1
            print(f"{name:16s} ERREUR\n{proc.stderr[-2000:]}")
            report.append({"scene": name, "erreur": proc.stderr[-2000:]})
            continue
        result = json.loads(line[len("RESULTAT "):])
        problems = verdict(result, checks)
        result["problemes"] = problems
        report.append(result)
        failures += bool(problems)
        print(f"{name:16s} {'OK ' if not problems else 'KO '} psnr {result['psnr']:5.1f}  "
              f"écart {result['mean']:4.2f}  décalage {result['shift_px']}  "
              f"rafale {(result.get('rafale') or {}).get('ecart_moyen', '-')}  "
              f"({time.time() - started:.0f} s)" + ("  -> " + "; ".join(problems) if problems else ""))
    (out / "rapport.json").write_text(json.dumps(report, indent=2, ensure_ascii=False),
                                      encoding="utf-8")
    print(f"\n{len(report) - failures}/{len(report)} scènes conformes. Rapport : {out / 'rapport.json'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
