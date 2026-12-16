"""Recette V0.6.0 : chaque préréglage exporté pour de vrai avec FFmpeg."""
import os, sys, subprocess, tempfile, json
os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from pathlib import Path
from PySide6.QtWidgets import QApplication
app=QApplication.instance() or QApplication([])
from cuvio.core.models import Project, MediaAsset, TimelineClip
from cuvio.engines.export_engine import ExportEngine
from cuvio.engines.export_presets import (PRESETS, ExportChoice, build_export_settings,
    probe_encoders, estimate_size_bytes, format_size)
from cuvio.infrastructure.ffmpeg_tools import FFmpegTools

def probe(path):
    out=subprocess.run(["ffprobe","-v","error","-show_streams","-show_format","-of","json",str(path)],capture_output=True,text=True).stdout
    return json.loads(out)

def make_project(d, W, H, seconds=6, keyframes=False):
    src=d/f"src_{W}x{H}.mp4"
    if not src.exists():
        subprocess.run(["ffmpeg","-v","error","-y","-f","lavfi","-i",f"testsrc2=s={W}x{H}:r=30:d={seconds}",
            "-f","lavfi","-i",f"sine=f=440:d={seconds}","-c:v","libx264","-pix_fmt","yuv420p","-c:a","aac","-shortest",str(src)],check=True)
    p=Project(); p.settings.width,p.settings.height=W,H; p.settings.fps_numerator=30; p.settings.fps_denominator=1
    p.media={"m":MediaAsset(id="m",source_path=str(src),filename=src.name,duration_us=seconds*1_000_000,width=W,height=H,
        fps_numerator=30,fps_denominator=1,video_codec="h264",has_audio=True)}
    clip=TimelineClip(id="c",media_id="m",timeline_start_us=0,source_in_us=0,source_out_us=seconds*1_000_000,track=0)
    p.timeline.clips=[clip]
    if keyframes:
        from cuvio.core.models import PropertyKeyframe
        clip.property_keyframes={"scale_percent":[PropertyKeyframe(0,100.0),PropertyKeyframe(seconds*1_000_000-1,140.0)]}
        assert clip.property_changes_over_time("scale_percent")
    return p

def run(only=None, keyframes=False):
    d=Path(tempfile.mkdtemp(prefix="r60_"))
    tools=FFmpegTools.locate(); enc=probe_encoders(tools.ffmpeg)
    print("encoders",enc)
    bad=[]
    for W,H in ((640,360),(360,640)):
        p=make_project(d,W,H,keyframes=keyframes)
        for preset in PRESETS:
            if only and preset.key not in only: continue
            for choice in (ExportChoice(preset=preset.key), ExportChoice(preset=preset.key, range_start_us=1_000_000, range_end_us=3_500_000)):
                st=build_export_settings(p,choice,enc)
                out=d/f"{preset.key}_{W}x{H}_{choice.range_end_us}.{st.container}"
                try:
                    ExportEngine(tools).export(p,out,settings=st)
                except Exception as e:
                    bad.append((preset.key,W,H,"EXC",str(e)[-300:])); continue
                info=probe(out); streams=info["streams"]; fmt=info["format"]
                dur=float(fmt.get("duration",0)); want=(st.duration_us(p))/1e6
                v=[s for s in streams if s["codec_type"]=="video"]; a=[s for s in streams if s["codec_type"]=="audio"]
                size=out.stat().st_size; est=estimate_size_bytes(st,st.duration_us(p))
                msg=f"{preset.key:12} {W}x{H} range={choice.range_end_us>0} -> {st.container} {v[0]['codec_name'] if v else '-'} {v[0]['width'] if v else ''}x{v[0]['height'] if v else ''} audio={a[0]['codec_name'] if a else '-'} dur={dur:.2f}/{want:.2f} size={format_size(size)} est={format_size(est[0]) if est else '?'} enc={st.video_encoder}"
                print(msg)
                if abs(dur-want)>0.25: bad.append((preset.key,W,H,"duration",dur,want))
                if st.video_codec!="none":
                    if not v: bad.append((preset.key,"no video")); continue
                    if (v[0]["width"],v[0]["height"])!=(st.final_width,st.final_height): bad.append((preset.key,W,H,"size",v[0]["width"],v[0]["height"],st.final_width,st.final_height))
                if st.video_codec not in ("gif",) and not a: bad.append((preset.key,"no audio"))
                if st.target_size_mb and size>st.target_size_mb*1024*1024: bad.append((preset.key,"too big",size))
    print("BAD",bad)
    return bad

if __name__=="__main__":
    only=sys.argv[1].split(",") if len(sys.argv)>1 and sys.argv[1] else None
    sys.exit(1 if run(only, keyframes="--kf" in sys.argv) else 0)
