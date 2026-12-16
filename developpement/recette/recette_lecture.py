"""Simulated real-time playback in the monitor (UI thread + warm thread)."""
import os, sys, time, tempfile
os.environ["QT_QPA_PLATFORM"]="offscreen"
os.environ["LOCALAPPDATA"]=tempfile.mkdtemp()
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QImage, QPixmap, QPainter
app=QApplication([])
from cuvio.core.models import Project, SubtitleCue, SubtitleWord
from cuvio.core.subtitle_styles import subtitle_style_definition
from cuvio.engines import subtitle_render as sr
from cuvio.services.bundled_fonts import ensure_bundled_fonts_registered
from cuvio.ui.video_monitor import FrameCanvas
from cuvio.services import title_texture_cache as _ttc
_DELAY=float(os.environ.get("DELAY","0"))
if _DELAY:
    _orig=_ttc.TitleTextureCache.descriptor
    def _slow(self,title,settings):
        if self._existing(self.key_for(title,settings)) is None: time.sleep(_DELAY)
        return _orig(self,title,settings)
    _ttc.TitleTextureCache.descriptor=_slow
ensure_bundled_fonts_registered()
CUES=[(0.69,3.53,"Yo la team!"),(4.02,5.68,"Donc,"),(5.72,6.30,"je vais faire les"),(6.30,7.30,"questions pour le mois"),(7.30,7.92,"de novembre."),(8.16,8.98,"Est-ce que ça"),(8.98,10.0,"va mieux au taf,"),(10.46,11.18,"Clément?"),(11.18,11.86,"Est-ce que...")]
sid=sys.argv[1]; W,H=map(int,sys.argv[2].split("x"))
p=Project(); p.settings.width,p.settings.height=W,H; p.settings.fps_numerator=30
for k,v in subtitle_style_definition(sid).track_values().items(): setattr(p.subtitle_track,k,v)
p.subtitle_track.burn_in=True
import json
p.subtitle_track.style_parameters.update(json.loads(os.environ.get("PARAMS","{}")))
p.subtitle_track.clamp()
cues=[]
for a,b,t in CUES:
    ws=t.split(); step=(b-a)/len(ws)
    cues.append(SubtitleCue(int(a*1e6),int(b*1e6),t,words=[SubtitleWord(w,int((a+i*step)*1e6),int((a+(i+1)*step)*1e6)) for i,w in enumerate(ws)]))
p.subtitles=cues
c=FrameCanvas(); c.resize(330,600)
frame=QImage(270,480,QImage.Format.Format_RGB32); frame.fill(0xff203040)
c._image=frame
c.set_context(p,None,0)
pix=QPixmap(330,600)
blank=[0]
def play(label, wait_before=0.0):
    time.sleep(wait_before)
    c.set_playing(True)
    t0=time.perf_counter(); paints=[]; missing=0; stale=0; frames=0; blank[0]=0
    while True:
        now=time.perf_counter()-t0
        if now>12.0: break
        pos=int(now*1e6)
        c.set_position(pos)
        a=time.perf_counter()
        c.render(pix)
        paints.append(time.perf_counter()-a)
        act=sr.active_subtitle_titles(p,pos)
        if act:
            from cuvio.services.title_texture_cache import shared_title_texture_cache
            key=c._entry_key(shared_title_texture_cache().key_for(act[0],p.settings),c._subtitle_preview_scale())
            if key not in c._title_images: missing+=1
            if c._title_image(act[0]) is None: blank[0]+=1
        frames+=1
        app.processEvents()
        nxt=(int(now*30)+1)/30
        sl=nxt-(time.perf_counter()-t0)
        if sl>0: time.sleep(sl)
    c.set_playing(False)
    paints.sort()
    print(f"{sid:16s} {label:10s} frames={frames} paint p50={paints[len(paints)//2]*1000:.1f}ms p95={paints[int(len(paints)*.95)]*1000:.1f}ms max={paints[-1]*1000:.0f}ms subtitle-not-ready={missing} INVISIBLE={blank[0]}",flush=True)
play("1re",0.0)
play("2e",0.5)
