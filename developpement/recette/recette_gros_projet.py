import os,time,random
os.environ["QT_QPA_PLATFORM"]="offscreen"
from cuvio.core.models import Project, SubtitleCue, SubtitleWord
from cuvio.core.subtitle_styles import subtitle_style_definition
from cuvio.engines import subtitle_render as sr
random.seed(1)
for sid in ("podcast","bubble","clean","gradient_karaoke"):
    p=Project(); p.settings.width,p.settings.height=1080,1920; p.settings.fps_numerator=30
    for k,v in subtitle_style_definition(sid).track_values().items(): setattr(p.subtitle_track,k,v)
    p.subtitle_track.burn_in=True; p.subtitle_track.clamp()
    cues=[]; t=0.0
    for i in range(3000):
        n=random.randint(2,5); words=[]
        for j in range(n):
            d=random.uniform(0.12,0.4); words.append(SubtitleWord(f"mot{j}",int(t*1e6),int((t+d)*1e6))); t+=d
        cues.append(SubtitleCue(words[0].start_us,words[-1].end_us," ".join(w.text for w in words),words=words))
        t+=random.choice([0,0,0.05,0.4])
    p.subtitles=cues
    t0=time.perf_counter(); sr.active_subtitle_titles(p,1_000_000); first=time.perf_counter()-t0
    t0=time.perf_counter()
    for k in range(300):
        sr.active_subtitle_titles(p,int(1800e6+k*33333))
    act=(time.perf_counter()-t0)/300
    t0=time.perf_counter()
    for k in range(20): sr.nearby_subtitle_titles(p,int(1800e6+k*500000),limit=24)
    near=(time.perf_counter()-t0)/20
    t0=time.perf_counter(); sr.nearby_subtitle_titles(p,int(1800e6),limit=300); n300=time.perf_counter()-t0
    t0=time.perf_counter(); L=sr.renderable_subtitle_titles(p); allt=time.perf_counter()-t0
    print(f"{sid:16s} cues=3000 index={first*1000:.0f}ms active/frame={act*1000:.2f}ms near24={near*1000:.1f}ms near300={n300*1000:.0f}ms all={allt:.1f}s layers={len(L)}",flush=True)
