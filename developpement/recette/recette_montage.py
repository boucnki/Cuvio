import os, random, sys
os.environ["QT_QPA_PLATFORM"]="offscreen"
sys.path.insert(0,"developpement/tests")
from test_subtitles_v04910 import _controller, _cue, S
from cuvio.core.models import TimelineClip
random.seed(3)
errors=0; checks=0
def source_of(ctrl, t):
    for c in ctrl.project.timeline.clips:
        if c.timeline_start_us <= t < c.timeline_end_us:
            return (c.media_id, round(c.source_in_us + (t - c.timeline_start_us) * c.speed_percent/100))
    return None
for trial in range(300):
    ctrl=_controller()
    # words source identity map before
    ref={}
    for cue in ctrl.project.subtitles:
        for w in cue.words: ref[(cue.id,w.text)]=source_of(ctrl,w.start_us)
    for step in range(6):
        clips=ctrl.project.timeline.clips
        if not clips: break
        c=random.choice(clips)
        op=random.choice(["split","move","delete","ripple","trims","trime","speed","nudge"])
        try:
            if op=="split": ctrl.split_at(random.randint(c.timeline_start_us, c.timeline_end_us), [c.id])
            elif op=="move": ctrl.move_clips([c.id], c.id, random.randint(0, 20*S))
            elif op=="delete": ctrl.delete_clips([c.id])
            elif op=="ripple": ctrl.delete_clips([c.id], ripple=True)
            elif op=="trims": ctrl.trim_start(c.id, random.randint(c.source_in_us, c.source_out_us))
            elif op=="trime": ctrl.trim_end(c.id, random.randint(c.source_in_us, c.source_out_us))
            elif op=="speed": ctrl.set_clip_speed(c.id, random.choice([50,100,150,200]))
            elif op=="nudge": ctrl.nudge_clips([c.id], random.randint(-30,30))
        except Exception as e:
            errors+=1; print("EXC",op,type(e).__name__,e); continue
        cues=ctrl.project.subtitles
        for a,b in zip(cues,cues[1:]):
            if a.start_us>b.start_us or a.end_us>b.start_us+1: errors+=1; print("overlap/order",op)
        for cue in cues:
            if cue.words and not cue.words_match_text(): errors+=1; print("words/text mismatch",op,cue.text,[w.text for w in cue.words])
            for w in cue.words:
                checks+=1
                src=source_of(ctrl,w.start_us)
                exp=ref.get((cue.id,w.text))
                if src is None or exp is None or src[0]!=exp[0] or abs(src[1]-exp[1])>2000:
                    errors+=1; print("word not on its sound",op,cue.text,w.text,src,exp); break
print("errors",errors,"word checks",checks)
