import os, random, tempfile, traceback
os.environ["QT_QPA_PLATFORM"]="offscreen"
from PySide6.QtWidgets import QApplication
app=QApplication([])
from cuvio.core.models import Project, SubtitleCue, SubtitleWord
from cuvio.core.subtitle_styles import SUBTITLE_STYLES, subtitle_style_definition
from cuvio.engines import subtitle_render as sr
from cuvio.services.bundled_fonts import ensure_bundled_fonts_registered
from cuvio.services.title_texture_cache import QtTitleTextureRenderer, SoftEffectsTitleRenderer, TitleTextureCache
ensure_bundled_fonts_registered()
random.seed(7)
VOC=["c'est","l'été","aujourd'hui","peut-être","100","%","!","?","…","«","»","😀","🔥","Clément","*mot*","**","*","—","-","a","très","extraordinairement","ÉCOLE","ça","va","bien","\n","  ","2026","OK."]
cache=TitleTextureCache(tempfile.mkdtemp(), SoftEffectsTitleRenderer(QtTitleTextureRenderer()))
errors={}
for trial in range(12):
    for d in SUBTITLE_STYLES:
        p=Project(); p.settings.width,p.settings.height=random.choice([(360,640),(640,360)]); p.settings.fps_numerator=random.choice([24,25,30,60])
        for k,v in d.track_values().items(): setattr(p.subtitle_track,k,v)
        p.subtitle_track.burn_in=True; p.subtitle_track.clamp()
        n=random.randint(1,9)
        toks=[random.choice(VOC) for _ in range(n)]
        text=" ".join(toks).strip() or "x"
        start=random.randint(0,2_000_000); step=random.choice([1000,20000,120000,300000])
        mode=random.choice(["timed","none","mismatch","zero"])
        ws=text.replace("\n"," ").split()
        words=[]
        if mode in("timed","zero"):
            words=[SubtitleWord(w.strip("*") or "x",start+i*step,start+(i+1)*step) for i,w in enumerate(ws)]
        elif mode=="mismatch":
            words=[SubtitleWord("autre",start,start+step)]
        end=start+(max(1,len(ws))*step if mode!="zero" else 1000)
        look={}
        if random.random()<0.35:
            other=random.choice(SUBTITLE_STYLES).track_values()
            other.pop("max_words",None)
            look={k:v for k,v in other.items() if random.random()<0.8}
            if random.random()<0.5: look["position_y_percent"]=float(random.randint(5,95))
        cues=[SubtitleCue(start,end,text,words=words,look=look)]
        if random.random()<0.3:  # overlapping SRT cue
            cues.append(SubtitleCue(start+step//2,end+500000,"chevauchement ici"))
        p.subtitles=cues
        try:
            for c in p.subtitles:
                for l in sr.subtitle_cue_layers(p,c):
                    cache.descriptor(l,p.settings)
            for t in range(start,end+500000,40000):
                sr.active_subtitle_titles(p,t)
            sr.nearby_subtitle_titles(p,start,limit=24)
        except Exception as e:
            key=(d.style_id,type(e).__name__,str(e)[:90])
            if key not in errors:
                errors[key]=(repr(text),mode)
                traceback.print_exc(limit=4)
for k,v in errors.items(): print(k,v)
print("errors",len(errors))
