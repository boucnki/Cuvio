"""Recette: every style x format x cue kind -> states, render, bounds."""
import os, sys, time, tempfile, traceback, json
os.environ["QT_QPA_PLATFORM"]="offscreen"
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QImage
import numpy as np
app=QApplication([])
from cuvio.core.models import Project, SubtitleCue, SubtitleWord
from cuvio.core.subtitle_styles import SUBTITLE_STYLES, subtitle_style_definition
from cuvio.engines import subtitle_render as sr
from cuvio.services.bundled_fonts import ensure_bundled_fonts_registered
from cuvio.services.title_texture_cache import QtTitleTextureRenderer, SoftEffectsTitleRenderer, TitleTextureCache
ensure_bundled_fonts_registered()
FORMATS=[(1080,1920,30,1),(1920,1080,25,1),(1280,720,60,1),(2160,3840,24,1)]
if len(sys.argv)>2: FORMATS=[tuple(map(int,f.split("x"))) for f in sys.argv[2].split(",")]
def cue(text,start,step,timed=True):
    ws=text.replace("\n"," ").split()
    words=[SubtitleWord(w.strip("*"),int((start+i*step)*1e6),int((start+(i+1)*step)*1e6)) for i,w in enumerate(ws)] if timed else []
    return SubtitleCue(int(start*1e6),int((start+max(step*len(ws),0.05))*1e6),text,words=words)
KINDS={
 "normal": lambda: cue("pour le mois de novembre.",1,0.25),
 "srt": lambda: cue("Une phrase importée sans minutage",1,0.3,False),
 "flash": lambda: cue("je vais faire",1,0.05),
 "long": lambda: cue("une phrase vraiment très longue avec beaucoup de mots pour tester le retour à la ligne",1,0.2),
 "bigword": lambda: cue("anticonstitutionnellement extraordinairement",1,0.5),
 "marked": lambda: cue("on a *deux* *mots* clés",1,0.25),
 "punct": lambda: cue("C'est l'été ! « Super », non ? 100 %",1,0.25),
 "oneword": lambda: cue("Clément?",1,0.6),
}
KS=os.environ.get("KINDS")
if KS: KINDS={k:v for k,v in KINDS.items() if k in KS.split(",")}
styles=sys.argv[1].split(",") if len(sys.argv)>1 and sys.argv[1]!="all" else [s.style_id for s in SUBTITLE_STYLES]
problems=[]
stats=[]
for (W,H,fps,den) in FORMATS:
    cache=TitleTextureCache(tempfile.mkdtemp(), SoftEffectsTitleRenderer(QtTitleTextureRenderer()))
    for sid in styles:
        for kind,make in KINDS.items():
            p=Project(); p.settings.width,p.settings.height=W,H; p.settings.fps_numerator=fps; p.settings.fps_denominator=den
            for k,v in subtitle_style_definition(sid).track_values().items(): setattr(p.subtitle_track,k,v)
            p.subtitle_track.burn_in=True; p.subtitle_track.clamp()
            c=make(); p.subtitles=[c]
            tag=f"{sid}/{kind}/{W}x{H}@{fps}"
            try:
                layers=sr.subtitle_cue_layers(p,c)
                t=time.perf_counter()
                # coverage: slices contiguous over cue
                for a,b in zip(layers,layers[1:]):
                    if a.timeline_start_us+a.duration_us!=b.timeline_start_us: problems.append((tag,"gap between states"))
                for l in layers:
                    d=cache.descriptor(l,p.settings)
                    im=QImage(str(d.path)).convertToFormat(QImage.Format.Format_ARGB32)
                    if im.isNull(): problems.append((tag,"null image")); continue
                    a=np.frombuffer(im.constBits(),np.uint8).reshape(im.height(),im.bytesPerLine())[:,:im.width()*4].reshape(im.height(),im.width(),4)[:,:,3]
                    ys,xs=np.nonzero(a>60)
                    if not len(xs):
                        if any(float(w[3])>0 for w in (l._subtitle_render or {}).get("state",[[0,0,0,1]])) or not l._subtitle_render:
                            problems.append((tag,f"empty image state {l.id[-3:]}"))
                        continue
                    # placement in frame (scale raster)
                    rs=max(1.0,d.raster_scale)
                    ch=d.height/rs; cw=d.width/rs
                    top=H/2+l.position_y-ch/2+ys.min()/rs; bot=H/2+l.position_y-ch/2+ys.max()/rs
                    left=W/2+l.position_x-cw/2+xs.min()/rs; right=W/2+l.position_x-cw/2+xs.max()/rs
                    if top<0 or bot>H or left<0 or right>W:
                        problems.append((tag,f"outside frame top={top:.0f} bot={bot:.0f} left={left:.0f} right={right:.0f}"))
                    if xs.min()<=0 or ys.min()<=0 or xs.max()>=im.width()-1 or ys.max()>=im.height()-1:
                        problems.append((tag,"ink touches texture edge (clipped?)"))
                el=time.perf_counter()-t
                stats.append((tag,len(layers),el))
            except Exception as e:
                problems.append((tag,"EXC "+type(e).__name__+": "+str(e)[:200]))
                traceback.print_exc(limit=3)
seen={}
for tag,msg in problems:
    key=(tag.split("/")[0],msg.split(" top")[0].split(" state")[0])
    seen.setdefault(key,[]).append(tag)
for (sid,msg),tags in sorted(seen.items()):
    print(f"{sid:18s} {msg:45s} x{len(tags)}  e.g. {tags[0]}")
print("cases",len(stats),"problems",len(problems))
worst=sorted(stats,key=lambda s:-s[1])[:5]; print("most states",worst)
slow=sorted(stats,key=lambda s:-s[2])[:5]; print("slowest",[(t,n,round(e,2)) for t,n,e in slow])
