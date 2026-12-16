import os, sys, subprocess, tempfile
os.environ["QT_QPA_PLATFORM"]="offscreen"
from pathlib import Path
import numpy as np
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QImage
app=QApplication([])
from cuvio.core.models import Project, SubtitleCue, SubtitleWord, MediaAsset, TimelineClip
from cuvio.core.subtitle_styles import SUBTITLE_STYLES, subtitle_style_definition
from cuvio.engines import subtitle_render as sr
from cuvio.engines.export_engine import ExportEngine, ExportSettings
from cuvio.infrastructure.ffmpeg_tools import FFmpegTools
from cuvio.services.bundled_fonts import ensure_bundled_fonts_registered
from cuvio.services.title_texture_cache import QtTitleTextureRenderer, SoftEffectsTitleRenderer, TitleTextureCache
ensure_bundled_fonts_registered()
W,H=360,640
d=Path(tempfile.mkdtemp()); src=d/"black.mp4"
subprocess.run(["ffmpeg","-v","error","-y","-f","lavfi","-i",f"color=c=0x203040:s={W}x{H}:r=30:d=4","-c:v","libx264","-pix_fmt","yuv420p",str(src)],check=True)
styles=sys.argv[1].split(",") if len(sys.argv)>1 else [s.style_id for s in SUBTITLE_STYLES]
bad=[]
for sid in styles:
    p=Project(); p.settings.width,p.settings.height=W,H; p.settings.fps_numerator=30
    for k,v in subtitle_style_definition(sid).track_values().items(): setattr(p.subtitle_track,k,v)
    p.subtitle_track.burn_in=True; p.subtitle_track.clamp()
    p.subtitle_track.entry_animation="none"; p.subtitle_track.exit_animation="none"
    ws="pour le mois *novembre*".split()
    p.subtitles=[SubtitleCue(300000,3300000," ".join(ws),words=[SubtitleWord(w.strip("*"),300000+i*500000,300000+(i+1)*500000) for i,w in enumerate(ws)])]
    p.media={"m":MediaAsset(id="m",source_path=str(src),filename="b.mp4",duration_us=4000000,width=W,height=H,fps_numerator=30,fps_denominator=1,video_codec="h264",has_audio=False)}
    p.timeline.clips=[TimelineClip(id="c",media_id="m",timeline_start_us=0,source_in_us=0,source_out_us=4000000,track=0)]
    cache=TitleTextureCache(d/f"tex_{sid}",SoftEffectsTitleRenderer(QtTitleTextureRenderer()))
    eng=ExportEngine(FFmpegTools.locate(),cache); eng.subtitle_track_cache.root=d/f"tracks_{sid}"
    st=ExportSettings(key="t",label="t",description="",width=W,height=H,fps_numerator=30,fps_denominator=1,audio_sample_rate=48000,preset="ultrafast",crf=10)
    out=d/f"{sid}.mp4"
    try:
        eng.export(p,out,settings=st)
    except Exception as e:
        bad.append((sid,"export EXC "+str(e)[:200])); continue
    layers=sr.subtitle_cue_layers(p,p.subtitles[0])
    raw=subprocess.run(["ffmpeg","-v","error","-i",str(out),"-f","rawvideo","-pix_fmt","rgb24","-"],capture_output=True,check=True).stdout
    ALL=np.frombuffer(raw,np.uint8).reshape(-1,H,W,3)
    worst=0
    for l in list(layers)[:: max(1,len(layers)//6)]+[layers[-1]]:
        t=(l.timeline_start_us+l.duration_us/2)/1e6
        # frame-centre time on 30fps grid
        frame=int(round(t*30))
        got=ALL[frame].astype(np.float32)
        act=sr.active_subtitle_titles(p,round(frame*1e6/30))
        base=np.zeros((H,W,3),np.float32); base[:]=(0x20,0x30,0x40)
        for layer in act:
            de=cache.descriptor(layer,p.settings)
            tex=QImage(str(de.path)).convertToFormat(QImage.Format.Format_RGBA8888_Premultiplied)
            ex=np.frombuffer(tex.constBits(),np.uint8).reshape(tex.height(),tex.bytesPerLine())[:,:tex.width()*4].reshape(tex.height(),tex.width(),4).astype(np.float32)
            rs=max(1.0,de.raster_scale)
            if rs!=1.0: bad.append((sid,"raster scale %s"%rs))
            x=round((W-de.width)/2+layer.position_x); y=round((H-de.height)/2+layer.position_y)
            y0,x0=max(0,y),max(0,x); y1,x1=min(H,y+de.height),min(W,x+de.width)
            crop=ex[y0-y:y1-y,x0-x:x1-x]
            base[y0:y1,x0:x1]=crop[:,:,:3]+base[y0:y1,x0:x1]*(1-crop[:,:,3:4]/255)
        diff=np.abs(base-got).mean(axis=2)
        mask=diff>40
        frac=mask.mean()
        worst=max(worst,frac)
        if frac>0.004:
            bad.append((sid,f"t={t:.2f} differing px {frac*100:.2f}%"))
            from PIL import Image
            Image.fromarray(np.concatenate([base,got],1).astype(np.uint8)).save(f"/tmp/a/recette/diff_{sid}_{t:.2f}.png")
    print(sid,"worst %.3f%%"%(worst*100),flush=True)
print("BAD",bad)
