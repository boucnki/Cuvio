"""Face tracks and face blur maths (V0.8.0).

The analysis samples the clip (about 10 images per second), detects faces and
links them into *tracks* (one track = one person while visible).  Rendering
blurs the chosen tracks with FFmpeg: for each track a fixed-size window is
cropped, blurred, given a soft oval edge and laid back on the picture; its
position follows the face through ``sendcmd``.  Everything here is pure
computation so the preview and the export share exactly the same numbers.
All coordinates are fractions of the picture (0..1, top-left origin).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

BLUR_STYLES: dict[str, str] = {
    "flou": "Flou",
    "flou_fort": "Flou fort",
}
DEFAULT_STYLE = "flou"

# A face missing for less than this keeps being blurred (missed detections).
GAP_TOLERANCE_US = 1_000_000
# Blur a little before the first and after the last detection.
EDGE_MARGIN_US = 200_000
# Track linking: a face lost longer than this starts a new track.
TRACK_TIMEOUT_US = 1_000_000
MERGE_GAP_US = 2_000_000
CONFIDENT_SCORE = 0.8
CONFIDENT_SAMPLES = 5
PAD_WIDTH = 1.35
PAD_HEIGHT = 1.45


@dataclass(frozen=True, slots=True)
class FaceSample:
    time_us: int
    x: float
    y: float
    w: float
    h: float
    score: float

    @property
    def cx(self) -> float:
        return self.x + self.w / 2.0

    @property
    def cy(self) -> float:
        return self.y + self.h / 2.0

    def to_list(self) -> list:
        return [self.time_us, round(self.x, 5), round(self.y, 5), round(self.w, 5),
                round(self.h, 5), round(self.score, 3)]

    @classmethod
    def from_list(cls, data) -> "FaceSample":
        return cls(int(data[0]), float(data[1]), float(data[2]), float(data[3]),
                   float(data[4]), float(data[5]))


@dataclass(frozen=True, slots=True)
class FaceTrack:
    """One continuous appearance of a face.  ``person`` groups the tracks of
    the same person (V0.8.1: recognised by their face, across shots)."""

    track_id: int
    samples: tuple[FaceSample, ...]
    person: int = 0

    @property
    def start_us(self) -> int:
        return self.samples[0].time_us

    @property
    def end_us(self) -> int:
        return self.samples[-1].time_us

    @property
    def score(self) -> float:
        values = sorted(sample.score for sample in self.samples)
        return values[len(values) // 2]

    @property
    def importance(self) -> float:
        return sum(sample.w * sample.h for sample in self.samples)

    @property
    def confident(self) -> bool:
        return self.score >= CONFIDENT_SCORE and len(self.samples) >= CONFIDENT_SAMPLES

    def best_sample(self) -> FaceSample:
        return max(self.samples, key=lambda item: (item.score, item.w * item.h))

    def to_dict(self) -> dict:
        return {"id": self.track_id, "person": self.person,
                "samples": [sample.to_list() for sample in self.samples]}

    @classmethod
    def from_dict(cls, data: dict) -> "FaceTrack":
        samples = tuple(FaceSample.from_list(item) for item in data.get("samples", []))
        track_id = int(data["id"])
        return cls(track_id, samples, int(data.get("person", track_id) or track_id))


@dataclass(frozen=True, slots=True)
class FacePerson:
    person_id: int
    tracks: tuple[FaceTrack, ...]

    @property
    def track_ids(self) -> tuple[int, ...]:
        return tuple(track.track_id for track in self.tracks)

    @property
    def samples(self) -> int:
        return sum(len(track.samples) for track in self.tracks)

    @property
    def score(self) -> float:
        values = sorted(s.score for track in self.tracks for s in track.samples)
        return values[len(values) // 2] if values else 0.0

    @property
    def importance(self) -> float:
        return sum(track.importance for track in self.tracks)

    @property
    def confident(self) -> bool:
        return self.score >= CONFIDENT_SCORE and self.samples >= CONFIDENT_SAMPLES

    def best_sample(self) -> FaceSample:
        return max((track.best_sample() for track in self.tracks),
                   key=lambda item: (item.score * min(1.0, item.w * 8), item.w * item.h))

    def best_track(self) -> FaceTrack:
        sample = self.best_sample()
        return next(track for track in self.tracks if sample in track.samples)

    def seconds_between(self, start_us: int, end_us: int, interval_us: int) -> float:
        count = sum(1 for track in self.tracks for s in track.samples
                    if start_us <= s.time_us <= end_us)
        return count * interval_us / 1_000_000


@dataclass(frozen=True, slots=True)
class FaceAnalysis:
    width: int
    height: int
    start_us: int
    end_us: int
    sample_interval_us: int
    tracks: tuple[FaceTrack, ...]
    detector: str = ""

    def to_dict(self) -> dict:
        return {
            "width": self.width,
            "height": self.height,
            "start_us": self.start_us,
            "end_us": self.end_us,
            "sample_interval_us": self.sample_interval_us,
            "detector": self.detector,
            "tracks": [track.to_dict() for track in self.tracks],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "FaceAnalysis":
        return cls(
            int(data["width"]), int(data["height"]), int(data["start_us"]),
            int(data["end_us"]), max(1, int(data.get("sample_interval_us", 100_000))),
            tuple(FaceTrack.from_dict(item) for item in data.get("tracks", [])),
            str(data.get("detector", "")),
        )

    def track(self, track_id: int) -> FaceTrack | None:
        for track in self.tracks:
            if track.track_id == int(track_id):
                return track
        return None

    def persons(self) -> list[FacePerson]:
        """People found, the most present first."""

        groups: dict[int, list[FaceTrack]] = {}
        for track in self.tracks:
            groups.setdefault(track.person or track.track_id, []).append(track)
        people = [FacePerson(pid, tuple(sorted(tracks, key=lambda t: t.start_us)))
                  for pid, tracks in groups.items()]
        people.sort(key=lambda person: person.importance, reverse=True)
        return people

    def main_person_id(self) -> int | None:
        people = self.persons()
        pool = [person for person in people if person.confident] or people
        return pool[0].person_id if pool else None

    def main_track_id(self) -> int | None:
        """The longest track of the main person (kept for older callers)."""

        main = self.main_person_id()
        tracks = [t for t in self.tracks if (t.person or t.track_id) == main]
        return max(tracks, key=lambda t: t.importance).track_id if tracks else None

    def default_selection(self) -> tuple[int, ...]:
        """Every reliable person except the main one (the person filming)."""

        main = self.main_person_id()
        return tuple(sorted(
            track_id
            for person in self.persons() if person.confident and person.person_id != main
            for track_id in person.track_ids
        ))


# ------------------------------------------------------------------ tracking
LINK_MIN_SIMILARITY = 0.25   # a face this different never continues a track
PERSON_SIMILARITY = 0.30     # average similarity to call two tracks one person


def _iou(a: FaceSample, b: FaceSample) -> float:
    left, top = max(a.x, b.x), max(a.y, b.y)
    right, bottom = min(a.x + a.w, b.x + b.w), min(a.y + a.h, b.y + b.h)
    inter = max(0.0, right - left) * max(0.0, bottom - top)
    union = a.w * a.h + b.w * b.h - inter
    return inter / union if union > 0 else 0.0


def _contained(inner: FaceSample, outer: FaceSample) -> float:
    left, top = max(inner.x, outer.x), max(inner.y, outer.y)
    right = min(inner.x + inner.w, outer.x + outer.w)
    bottom = min(inner.y + inner.h, outer.y + outer.h)
    inter = max(0.0, right - left) * max(0.0, bottom - top)
    return inter / max(1e-9, inner.w * inner.h)


def suppress_nested(faces: list) -> list:
    """Drop a box lying mostly inside a bigger one (eye or glasses detected
    as a second face).  Items are samples, or tuples whose first item is the
    sample (extra data such as the face signature follows it)."""

    def box(item):
        return item[0] if isinstance(item, tuple) else item

    ordered = sorted(faces, key=lambda item: box(item).w * box(item).h, reverse=True)
    kept: list = []
    for face in ordered:
        if any(_contained(box(face), box(other)) > 0.6 for other in kept):
            continue
        kept.append(face)
    return kept


def _close(previous: FaceSample, face: FaceSample) -> float:
    """Match score (higher is better), 0 when the boxes cannot be the same face."""

    overlap = _iou(previous, face)
    size = max(previous.w, previous.h, face.w, face.h)
    distance = math.hypot(previous.cx - face.cx, previous.cy - face.cy)
    if overlap <= 0.05 and distance > 0.75 * size:
        return 0.0
    return overlap + max(0.0, 1.0 - distance / max(1e-9, size))


def _unit(vector):
    norm = math.sqrt(sum(value * value for value in vector))
    return [value / norm for value in vector] if norm > 1e-9 else None


def _mean(vectors):
    vectors = [v for v in vectors if v is not None]
    if not vectors:
        return None
    size = len(vectors[0])
    return _unit([sum(v[i] for v in vectors) / len(vectors) for i in range(size)])


def _dot(a, b) -> float:
    return sum(x * y for x, y in zip(a, b))


class _Track:
    __slots__ = ("samples", "signatures")

    def __init__(self, sample: FaceSample, signature) -> None:
        self.samples = [sample]
        self.signatures = [signature] if signature is not None else []

    def recent_signature(self):
        return _mean(self.signatures[-5:])

    def signature(self):
        return _mean(self.signatures)


def build_tracks(frames) -> list[FaceTrack]:
    """Link per-sample detections into tracks, then group tracks into people.

    ``frames``: ``(time_us, faces)`` or ``(time_us, faces, signatures)`` where
    signatures are face-recognition vectors (or None) parallel to faces.
    Without signatures, every track is its own person (Haar fallback).
    """

    active: list[_Track] = []
    finished: list[_Track] = []
    for frame in sorted(frames, key=lambda item: item[0]):
        time_us, faces = frame[0], list(frame[1])
        signatures = list(frame[2]) if len(frame) > 2 and frame[2] is not None else [None] * len(faces)
        signatures = [(_unit(list(s)) if s is not None else None) for s in signatures]
        still: list[_Track] = []
        for track in active:
            (still if time_us - track.samples[-1].time_us <= TRACK_TIMEOUT_US else finished).append(track)
        active = still
        pairs = []
        for t_index, track in enumerate(active):
            recent = track.recent_signature()
            for f_index, face in enumerate(faces):
                score = _close(track.samples[-1], face)
                if score <= 0.0:
                    continue
                signature = signatures[f_index]
                if recent is not None and signature is not None:
                    similarity = _dot(recent, signature)
                    if similarity < LINK_MIN_SIMILARITY:
                        continue  # another person at the same place (shot change)
                    score += similarity
                pairs.append((score, t_index, f_index))
        used_tracks: set[int] = set()
        used_faces: set[int] = set()
        for _score, t_index, f_index in sorted(pairs, reverse=True):
            if t_index in used_tracks or f_index in used_faces:
                continue
            used_tracks.add(t_index)
            used_faces.add(f_index)
            active[t_index].samples.append(faces[f_index])
            if signatures[f_index] is not None:
                active[t_index].signatures.append(signatures[f_index])
        for f_index, face in enumerate(faces):
            if f_index not in used_faces:
                active.append(_Track(face, signatures[f_index]))
    finished.extend(active)
    tracks = _merge_fragments(finished)
    persons = _group_people(tracks)
    # A lone detection is kept only when it belongs to a known person.
    kept = []
    for index, track in enumerate(tracks):
        person = persons[index]
        size = sum(len(tracks[j].samples) for j in range(len(tracks)) if persons[j] == person)
        if size >= 2:
            kept.append((track, person))
    kept.sort(key=lambda item: sum(s.w * s.h for s in item[0].samples), reverse=True)
    # Person numbers: most present first.
    weight: dict[int, float] = {}
    for track, person in kept:
        weight[person] = weight.get(person, 0.0) + sum(s.w * s.h for s in track.samples)
    order = {person: rank + 1 for rank, person in
             enumerate(sorted(weight, key=lambda p: weight[p], reverse=True))}
    return [
        FaceTrack(index + 1, tuple(track.samples), order[person])
        for index, (track, person) in enumerate(kept)
    ]


def _merge_fragments(tracks: list[_Track]) -> list[_Track]:
    """Join a track that stops and another that starts at the same place."""

    tracks = sorted(tracks, key=lambda track: track.samples[0].time_us)
    merged: list[_Track] = []
    for track in tracks:
        target = None
        for candidate in merged:
            gap = track.samples[0].time_us - candidate.samples[-1].time_us
            if not (0 < gap <= MERGE_GAP_US and _close(candidate.samples[-1], track.samples[0]) > 0.0):
                continue
            a, b = candidate.recent_signature(), track.signature()
            if a is not None and b is not None and _dot(a, b) < PERSON_SIMILARITY:
                continue
            target = candidate
            break
        if target is None:
            merged.append(track)
        else:
            target.samples.extend(track.samples)
            target.signatures.extend(track.signatures)
    return merged


def _overlap(a: _Track, b: _Track) -> bool:
    start = max(a.samples[0].time_us, b.samples[0].time_us)
    end = min(a.samples[-1].time_us, b.samples[-1].time_us)
    return end - start > 200_000


def _group_people(tracks: list[_Track]) -> list[int]:
    """Agglomerative grouping of tracks by face signature (average linkage).

    Two tracks visible at the same time are never the same person.  The
    similarity of two groups is the average of their tracks' similarities,
    weighted by their number of detections.
    """

    import numpy as np  # type: ignore

    count = len(tracks)
    if count == 0:
        return []
    signatures = [track.signature() for track in tracks]
    sizes = np.array([len(track.samples) for track in tracks], dtype=np.float64)
    known = np.array([sig is not None for sig in signatures])
    dim = next((len(sig) for sig in signatures if sig is not None), 1)
    matrix = np.zeros((count, dim))
    for index, sig in enumerate(signatures):
        if sig is not None:
            matrix[index] = sig
    weights = np.outer(sizes, sizes) * np.outer(known, known)
    sums = (matrix @ matrix.T) * weights
    starts = np.array([t.samples[0].time_us for t in tracks])
    ends = np.array([t.samples[-1].time_us for t in tracks])
    blocked = (np.minimum.outer(ends, ends) - np.maximum.outer(starts, starts)) > 200_000
    np.fill_diagonal(blocked, True)
    alive = np.ones(count, dtype=bool)
    members = [[index] for index in range(count)]
    while True:
        with np.errstate(invalid="ignore", divide="ignore"):
            average = np.where(weights > 0, sums / np.where(weights > 0, weights, 1), -np.inf)
        average[blocked] = -np.inf
        average[~alive, :] = -np.inf
        average[:, ~alive] = -np.inf
        flat = int(np.argmax(average))
        a, b = divmod(flat, count)
        if not np.isfinite(average[a, b]) or average[a, b] < PERSON_SIMILARITY:
            break
        if a > b:
            a, b = b, a
        sums[a, :] += sums[b, :]
        sums[:, a] = sums[a, :]
        weights[a, :] += weights[b, :]
        weights[:, a] = weights[a, :]
        blocked[a, :] |= blocked[b, :]
        blocked[:, a] = blocked[a, :]
        blocked[a, a] = True
        alive[b] = False
        members[a].extend(members[b])
        members[b] = []
    result = [0] * count
    number = 0
    for group in members:
        if group:
            number += 1
            for index in group:
                result[index] = number
    return result


# ------------------------------------------------------------------- render
@dataclass(frozen=True, slots=True)
class BlurWindow:
    """One blurred oval: fixed size, position per frame (None = hidden)."""

    w: float
    h: float
    times_us: tuple[int, ...]
    xs: tuple[float | None, ...]
    ys: tuple[float | None, ...]


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(fraction * (len(ordered) - 1)))))
    return ordered[index]


SEGMENT_RATIO = 1.35
SEGMENT_MIN_US = 1_000_000
MAX_SEGMENTS = 4


def _segments(track: FaceTrack) -> list[tuple[int, int]]:
    """Index ranges of a track where the face keeps about the same size.

    A window has a fixed size, so a face that comes closer gets a new window
    instead of one huge oval covering half of the picture all along.
    """

    samples = track.samples
    ranges: list[list[int]] = [[0, 0]]
    low = high = samples[0].w
    for index in range(1, len(samples)):
        size = samples[index].w
        start = ranges[-1][0]
        long_enough = samples[index - 1].time_us - samples[start].time_us >= SEGMENT_MIN_US
        if long_enough and max(high, size) / max(1e-9, min(low, size)) > SEGMENT_RATIO:
            ranges.append([index, index])
            low = high = size
        else:
            ranges[-1][1] = index
            low, high = min(low, size), max(high, size)
    while len(ranges) > MAX_SEGMENTS:
        # Merge the shortest segment into its shorter neighbour.
        spans = [samples[b].time_us - samples[a].time_us for a, b in ranges]
        index = spans.index(min(spans))
        if index == 0:
            other = 1
        elif index == len(ranges) - 1:
            other = index - 1
        else:
            other = index - 1 if spans[index - 1] <= spans[index + 1] else index + 1
        first, second = sorted((index, other))
        ranges[first] = [ranges[first][0], ranges[second][1]]
        del ranges[second]
    return [(a, b) for a, b in ranges]


def _extrapolate(samples, time_us: int) -> tuple[float, float]:
    """Face centre continued with its recent speed (edge margins only).

    A face leaving (or entering) the picture fast is usually lost a few
    images before it really disappears (motion blur, cut by the edge): it is
    then pushed toward that edge faster, so the blur never stays behind it.
    """

    near = samples[0] if time_us <= samples[0].time_us else samples[-1]
    if len(samples) < 2:
        return near.cx, near.cy
    first, last = samples[0], samples[-1]
    span = max(1, last.time_us - first.time_us)
    if span > 600_000:
        return near.cx, near.cy
    speed_x = (last.cx - first.cx) / span
    speed_y = (last.cy - first.cy) / span
    delta = time_us - near.time_us  # negative before the first detection
    result = []
    for centre, speed, size in ((near.cx, speed_x, near.w), (near.cy, speed_y, near.h)):
        shift = speed * delta
        moving_out = (shift < 0 and centre - size / 2 + speed * delta * 5 < 0) or \
                     (shift > 0 and centre + size / 2 + speed * delta * 5 > 1)
        if moving_out and abs(speed) * 1_000_000 > 0.4:
            shift *= 3.0  # leaving the picture: follow it to the edge
            limit = size * 1.5
        else:
            limit = size * 0.75
        result.append(centre + max(-limit, min(limit, shift)))
    return result[0], result[1]


def blur_window(
    track: FaceTrack,
    frame_interval_us: float,
    first: int = 0,
    last: int | None = None,
) -> BlurWindow:
    """Window for the samples ``first..last`` of a track (whole track by
    default); positions follow the whole track, the window is shown only
    during its own part."""

    samples = track.samples
    last = len(samples) - 1 if last is None else last
    part = samples[first:last + 1]
    w = min(1.0, max(0.03, _percentile([s.w for s in part], 0.9) * PAD_WIDTH))
    h = min(1.0, max(0.03, _percentile([s.h for s in part], 0.9) * PAD_HEIGHT))
    step = max(1.0, float(frame_interval_us))
    start = part[0].time_us - (EDGE_MARGIN_US if first == 0 else 0)
    end = (part[-1].time_us + EDGE_MARGIN_US if last == len(samples) - 1
           else samples[last + 1].time_us)
    times: list[int] = []
    xs: list[float | None] = []
    ys: list[float | None] = []
    index = 0
    count = int(math.floor((end - start) / step)) + 1
    for number in range(count):
        time_us = int(round(start + number * step))
        while index + 1 < len(samples) and samples[index + 1].time_us <= time_us:
            index += 1
        current = samples[index]
        if time_us <= samples[0].time_us:
            # Before the first detection: keep the face's motion (it is
            # usually entering the picture, partly hidden by the edge).
            cx, cy = _extrapolate(samples[:3], time_us)
        elif index + 1 >= len(samples):
            cx, cy = _extrapolate(samples[-3:], time_us)
        else:
            following = samples[index + 1]
            span = following.time_us - current.time_us
            if span > GAP_TOLERANCE_US:
                # Long absence: hidden unless close to one of the two ends.
                if (time_us - current.time_us > EDGE_MARGIN_US
                        and following.time_us - time_us > EDGE_MARGIN_US):
                    times.append(time_us)
                    xs.append(None)
                    ys.append(None)
                    continue
                near = current if time_us - current.time_us <= EDGE_MARGIN_US else following
                cx, cy = near.cx, near.cy
            else:
                ratio = (time_us - current.time_us) / max(1, span)
                cx = current.cx + (following.cx - current.cx) * ratio
                cy = current.cy + (following.cy - current.cy) * ratio
        times.append(time_us)
        xs.append(min(1.0 - w, max(0.0, cx - w / 2.0)))
        ys.append(min(1.0 - h, max(0.0, cy - h / 2.0)))
    return BlurWindow(w, h, tuple(times), tuple(xs), tuple(ys))


def blur_windows(
    analysis: FaceAnalysis, track_ids, frame_interval_us: float
) -> list[BlurWindow]:
    windows = []
    for track_id in track_ids:
        track = analysis.track(int(track_id))
        if track is None or not track.samples:
            continue
        for first, last in _segments(track):
            windows.append(blur_window(track, frame_interval_us, first, last))
    return windows


def command_lines(
    windows: list[BlurWindow],
    *,
    seek_start_us: int,
    first_us: int,
    last_us: int,
    name: str,
    frame_interval_us: float,
) -> list[str]:
    """``sendcmd`` lines moving every window (times relative to ``-ss``).

    Commands fire half a frame early; a line is written only when a window
    moves or appears/disappears.  Before its first position a window is
    parked outside the picture.
    """

    half = float(frame_interval_us) / 2.0
    lo = first_us - 2 * frame_interval_us
    hi = last_us + 2 * frame_interval_us
    events: dict[float, list[str]] = {}
    for number, window in enumerate(windows):
        crop, over = f"crop@{name}c{number}", f"overlay@{name}o{number}"
        previous = "unset"
        for time_us, x, y in zip(window.times_us, window.xs, window.ys):
            if time_us < lo or time_us > hi:
                continue
            if x is None or y is None:
                state = "off"
                parts = [f"{over} x W*4", f"{over} y H*4"]
            else:
                state = f"{x:.4f},{y:.4f}"
                parts = [f"{crop} x iw*{x:.4f}", f"{crop} y ih*{y:.4f}",
                         f"{over} x W*{x:.4f}", f"{over} y H*{y:.4f}"]
            if state == previous:
                continue
            previous = state
            moment = max(0.0, (time_us - seek_start_us - half) / 1_000_000)
            events.setdefault(round(moment, 6), []).extend(parts)
        # Hide after the last position.
        if window.times_us and window.times_us[-1] + frame_interval_us <= hi and previous != "off":
            moment = max(0.0, (window.times_us[-1] + frame_interval_us - seek_start_us - half)
                         / 1_000_000)
            events.setdefault(round(moment, 6), []).extend(
                [f"{over} x W*4", f"{over} y H*4"]
            )
    return [f"{moment:.6f} {', '.join(parts)};" for moment, parts in sorted(events.items())]


def active_spans(
    windows: list[BlurWindow], seek_start_us: int, frame_interval_us: float
) -> list[tuple[float, float]]:
    """When each window is visible, in seconds after the input ``-ss``.

    Used as ``enable`` ranges so a hidden window costs (almost) nothing.
    """

    spans = []
    for window in windows:
        shown = [t for t, x in zip(window.times_us, window.xs) if x is not None]
        if not shown:
            spans.append((-1.0, -1.0))
            continue
        start = (shown[0] - seek_start_us - 2 * frame_interval_us) / 1_000_000
        end = (shown[-1] - seek_start_us + 2 * frame_interval_us) / 1_000_000
        spans.append((round(start, 4), round(end, 4)))
    return spans


def render_filters(
    windows: list[BlurWindow], command_file: str, name: str, style: str,
    spans: list[tuple[float, float]] | None = None,
) -> list[str]:
    """Filter items for the comma-joined clip chain (before trim and speed).

    Each window adds a small branch: split, crop, blur, oval mask, overlay.
    The labels are unique per ``name`` so several clips can be blurred.
    """

    if not windows:
        return []
    # Une seule coupe large (split=N+1) puis une chaine d'overlay lineaire.
    # Des "losanges" split/overlay enchaines rendent la configuration de
    # FFmpeg exponentielle : 15 fenetres ne demarraient jamais (V0.8.1).
    count = len(windows)
    base = f"{name}b"
    parts = "".join(f"[{name}p{number}]" for number in range(count))
    graph = [f"sendcmd=f='{command_file}',split={count + 1}[{base}]{parts}"]
    current = base
    for number, window in enumerate(windows):
        part, mask = f"{name}p{number}", f"{name}m{number}"
        blurred, alpha = f"{name}k{number}", f"{name}a{number}"
        if style == "flou_fort":
            effect = "boxblur=lr='max(1,min(w,h)/4-1)':lp=3"
        else:
            effect = "boxblur=lr='min(w,h)/7':lp=2"
        size = 16
        if spans is not None and number < len(spans):
            start, end = spans[number]
            enable = f":enable='between(t,{start:.4f},{end:.4f})'"
        else:
            enable = ""
        effect += enable
        crop = (
            f"crop@{name}c{number}=w=max({size}\\,trunc(iw*{window.w:.4f}/{size})*{size}):"
            f"h=max({size}\\,trunc(ih*{window.h:.4f}/{size})*{size}):x=0:y=0"
        )
        out = "" if number == count - 1 else f"[{name}o{number}]"
        graph.append(
            f";[{part}]{crop},{effect},split[{blurred}][{mask}];"
            f"[{mask}]scale=iw/8:ih/8:flags=area,format=gray,"
            "geq=lum='255*clip((1-pow(abs(X+0.5-W/2)/(W/2),3)-pow(abs(Y+0.5-H/2)/(H/2),3))*4,0,1)',"
            f"scale=iw*8:ih*8:flags=bilinear[{alpha}];"
            f"[{blurred}][{alpha}]alphamerge[{blurred}x];"
            f"[{current}][{blurred}x]overlay@{name}o{number}=x=W*4:y=H*4{enable}{out}"
        )
        current = f"{name}o{number}"
    items = ["".join(graph)]
    return items


__all__ = [
    "BLUR_STYLES",
    "BlurWindow",
    "DEFAULT_STYLE",
    "FaceAnalysis",
    "FacePerson",
    "FaceSample",
    "FaceTrack",
    "active_spans",
    "blur_window",
    "blur_windows",
    "build_tracks",
    "command_lines",
    "render_filters",
    "suppress_nested",
]
