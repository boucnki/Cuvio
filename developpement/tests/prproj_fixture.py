"""Petit projet Premiere Pro (.prproj) écrit à la main pour les tests (V0.23.1)."""

from __future__ import annotations

import gzip
from pathlib import Path

TICKS = 254_016_000_000
VIDEO = "228cda18-3625-4d2d-951e-348879e4ed93"
AUDIO = "80b8e3d5-6dca-4195-aefb-cb5f407ab009"


def t(seconds: float) -> int:
    return int(round(seconds * TICKS))


def write_prproj(path: Path, media_path: str, *, fps_tpf: int = 10_160_640_000,
                 second_sequence: bool = True) -> Path:
    """Séquence « Montage » : V1 = deux plans du média (le 2e à 200 %), A1 = leur son ;
    séquence « Vide » sans plan ; séquence « Courte » d'un plan (si demandé)."""

    parts = ['<?xml version="1.0" encoding="UTF-8" ?>', '<PremiereData Version="3">']
    parts.append(f'''
<Media ObjectUID="m-1" ClassID="x" Version="30">
  <ActualMediaFilePath>{media_path}</ActualMediaFilePath>
  <FilePath>{media_path}</FilePath>
  <VideoStream ObjectRef="50"/>
  <AudioStream ObjectRef="51"/>
</Media>
<VideoStream ObjectID="50" ClassID="x" Version="7"><FrameRect>0,0,320,240</FrameRect>
  <FrameRate>{fps_tpf}</FrameRate><Duration>{t(10)}</Duration></VideoStream>
<AudioStream ObjectID="51" ClassID="x" Version="7"><Duration>{t(10)}</Duration></AudioStream>
<VideoMediaSource ObjectID="60" ClassID="x" Version="2"><MediaSource Version="4">
  <Media ObjectURef="m-1"/></MediaSource></VideoMediaSource>
<AudioMediaSource ObjectID="61" ClassID="x" Version="2"><MediaSource Version="4">
  <Media ObjectURef="m-1"/></MediaSource></AudioMediaSource>''')

    def clip(oid: int, kind: str, src: int, tin: float, tout: float, item: int, start: float,
             end: float, sub: int, fit: bool = False) -> str:
        tag = "VideoClip" if kind == "v" else "AudioClip"
        item_tag = "VideoClipTrackItem" if kind == "v" else "AudioClipTrackItem"
        policy = "<ScaleToFramePolicy>1</ScaleToFramePolicy>" if fit else ""
        return f'''
<{tag} ObjectID="{oid}" ClassID="x" Version="11"><Clip Version="18"><Source ObjectRef="{src}"/>
  <InPoint>{t(tin)}</InPoint><OutPoint>{t(tout)}</OutPoint></Clip>{policy}</{tag}>
<SubClip ObjectID="{sub}" ClassID="x" Version="6"><Clip ObjectRef="{oid}"/><Name>plan {oid}</Name></SubClip>
<{item_tag} ObjectID="{item}" ClassID="x" Version="8"><ClipTrackItem Version="8">
  <TrackItem Version="4"><Start>{t(start)}</Start><End>{t(end)}</End></TrackItem>
  <SubClip ObjectRef="{sub}"/></ClipTrackItem></{item_tag}>'''

    parts.append(clip(100, "v", 60, 1, 3, 200, 0, 2, 300, fit=True))
    parts.append(clip(101, "v", 60, 4, 8, 201, 2, 4, 301))
    parts.append(clip(102, "a", 61, 1, 3, 202, 0, 2, 302))
    parts.append(clip(103, "a", 61, 4, 8, 203, 2, 4, 303))
    parts.append(f'''
<VideoClipTrack ObjectUID="vt-1" ClassID="x" Version="1"><ClipTrack Version="2">
  <Track Version="4"><Index>0</Index><IsMuted>false</IsMuted></Track>
  <ClipItems Version="3"><TrackItems Version="1">
    <TrackItem Index="0" ObjectRef="200"/><TrackItem Index="1" ObjectRef="201"/>
  </TrackItems></ClipItems></ClipTrack></VideoClipTrack>
<AudioClipTrack ObjectUID="at-1" ClassID="x" Version="1"><ClipTrack Version="2">
  <Track Version="4"><Index>0</Index></Track>
  <ClipItems Version="3"><TrackItems Version="1">
    <TrackItem Index="0" ObjectRef="202"/><TrackItem Index="1" ObjectRef="203"/>
  </TrackItems></ClipItems></ClipTrack></AudioClipTrack>
<VideoTrackGroup ObjectID="400" ClassID="x" Version="13"><TrackGroup Version="1">
  <Tracks Version="1"><Track Index="0" ObjectURef="vt-1"/></Tracks>
  <FrameRate>{fps_tpf}</FrameRate></TrackGroup><FrameRect>0,0,1080,1920</FrameRect></VideoTrackGroup>
<AudioTrackGroup ObjectID="401" ClassID="x" Version="13"><TrackGroup Version="1">
  <Tracks Version="1"><Track Index="0" ObjectURef="at-1"/></Tracks></TrackGroup></AudioTrackGroup>
<Sequence ObjectUID="s-1" ClassID="x" Version="12"><TrackGroups Version="1">
  <TrackGroup Index="0" Version="1"><First>{AUDIO}</First><Second ObjectRef="401"/></TrackGroup>
  <TrackGroup Index="1" Version="1"><First>{VIDEO}</First><Second ObjectRef="400"/></TrackGroup>
  </TrackGroups><Name>Montage</Name></Sequence>
<VideoTrackGroup ObjectID="410" ClassID="x" Version="13"><TrackGroup Version="1">
  <Tracks Version="1"/><FrameRate>{fps_tpf}</FrameRate></TrackGroup><FrameRect>0,0,1920,1080</FrameRect></VideoTrackGroup>
<Sequence ObjectUID="s-2" ClassID="x" Version="12"><TrackGroups Version="1">
  <TrackGroup Index="0" Version="1"><First>{VIDEO}</First><Second ObjectRef="410"/></TrackGroup>
  </TrackGroups><Name>Vide</Name></Sequence>''')
    if second_sequence:
        parts.append(clip(110, "v", 60, 0, 1, 210, 0, 1, 310))
        parts.append(f'''
<VideoClipTrack ObjectUID="vt-2" ClassID="x" Version="1"><ClipTrack Version="2">
  <Track Version="4"><Index>0</Index></Track>
  <ClipItems Version="3"><TrackItems Version="1"><TrackItem Index="0" ObjectRef="210"/>
  </TrackItems></ClipItems></ClipTrack></VideoClipTrack>
<VideoTrackGroup ObjectID="420" ClassID="x" Version="13"><TrackGroup Version="1">
  <Tracks Version="1"><Track Index="0" ObjectURef="vt-2"/></Tracks>
  <FrameRate>{fps_tpf}</FrameRate></TrackGroup><FrameRect>0,0,1920,1080</FrameRect></VideoTrackGroup>
<Sequence ObjectUID="s-3" ClassID="x" Version="12"><TrackGroups Version="1">
  <TrackGroup Index="0" Version="1"><First>{VIDEO}</First><Second ObjectRef="420"/></TrackGroup>
  </TrackGroups><Name>Courte</Name></Sequence>''')
    parts.append("</PremiereData>")
    path.write_bytes(gzip.compress("\n".join(parts).encode("utf-8")))
    return path
