"""V0.16.2 : paroles d'une chanson cherchées en ligne (sans Qt).

Whisper se trompe sur un chant et ne couvre pas tout le morceau (17 phrases
entre 0:30 et 1:25 sur une chanson de 3 min chez Clément). Pour une chanson
connue, les paroles exactes existent déjà, souvent **synchronisées** ligne par
ligne (format LRC). On les demande à LRCLIB (lrclib.net, base libre et
gratuite, sans compte) :

1. ``guess_song`` : artiste et titre d'après le nom du fichier ;
2. ``find_lyrics`` : la meilleure fiche (paroles synchronisées d'abord, durée
   la plus proche) ;
3. ``cues_from_synced`` : les lignes datées deviennent des sous-titres ;
   ``align_plain`` : sans dates, les lignes sont posées sur les mots entendus
   par Whisper ; ``offset_from_heard`` : décalage quand le fichier a une
   introduction que la fiche n'a pas (clip vidéo).

Rien n'est envoyé d'autre que l'artiste, le titre et la durée.
"""

from __future__ import annotations

import json
import re
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from difflib import SequenceMatcher

from cuvio.core.models import SubtitleCue
from cuvio.core.models.subtitle import SubtitleWord

API = "https://lrclib.net/api"
USER_AGENT = "Cuvio (logiciel de montage ; paroles synchronisees)"
MAX_LINE_US = 7_000_000
MIN_LINE_US = 400_000

_NOISE = re.compile(
    r"\b(clip officiel|official (music )?video|official audio|audio officiel|lyrics?( video)?|"
    r"paroles|visualizer|hd|hq|4k|remaster(ed)?( \d{4})?|video oficial|m/?v)\b", re.I)


@dataclass(slots=True)
class LyricsRecord:
    artist: str
    title: str
    duration_s: float
    synced: str = ""
    plain: str = ""
    instrumental: bool = False

    @property
    def has_synced(self) -> bool:
        return bool(self.synced.strip())


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", str(text).casefold())
    kept = "".join(c for c in decomposed if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", kept).strip()


def guess_song(filename: str) -> tuple[str, str]:
    """(« artiste », « titre ») d'après un nom de fichier ; artiste vide si
    le nom n'a pas la forme « Artiste - Titre »."""

    name = re.sub(r"\.[A-Za-z0-9]{2,5}$", "", str(filename))
    name = re.sub(r"[_]+", " ", name)
    name = re.sub(r"\[[^\]]*\]", " ", name)                  # [identifiant YouTube]
    name = re.sub(r"\(([^)]*)\)", lambda m: " " if _NOISE.search(m.group(1)) else m.group(0), name)
    name = _NOISE.sub(" ", name)
    name = re.sub(r"^\s*\d{1,2}[\s._-]+(?=\D)", "", name)    # « 03 - Titre »
    name = re.sub(r"[_]+", " ", name)
    name = re.sub(r"\s+", " ", name).strip(" -–—")
    parts = re.split(r"\s+[-–—]\s+", name, maxsplit=1)
    if len(parts) == 2 and parts[0].strip() and parts[1].strip():
        return parts[0].strip(), parts[1].strip()
    return "", name


def _http_json(url: str, timeout: float):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                                   "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            return json.loads(response.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def _record(data) -> LyricsRecord | None:
    if not isinstance(data, dict):
        return None
    return LyricsRecord(
        artist=str(data.get("artistName") or ""),
        title=str(data.get("trackName") or data.get("name") or ""),
        duration_s=float(data.get("duration") or 0.0),
        synced=str(data.get("syncedLyrics") or ""),
        plain=str(data.get("plainLyrics") or ""),
        instrumental=bool(data.get("instrumental")),
    )


def find_lyrics(artist: str, title: str, duration_s: float, *,
                fetch: Callable[[str, float], object] | None = None,
                timeout: float = 8.0) -> LyricsRecord | None:
    """La meilleure fiche pour ce morceau, ou None. ``fetch(url, timeout)`` se
    remplace dans les tests. Lève ``OSError`` si le réseau ne répond pas."""

    fetch = fetch or _http_json
    title = title.strip()
    if not title:
        return None
    candidates: list[LyricsRecord] = []
    if artist.strip() and duration_s > 0:
        query = urllib.parse.urlencode({"artist_name": artist.strip(), "track_name": title,
                                        "duration": int(round(duration_s))})
        record = _record(fetch(f"{API}/get?{query}", timeout))
        if record is not None:
            candidates.append(record)
    if not any(c.has_synced for c in candidates):
        values = {"track_name": title}
        if artist.strip():
            values["artist_name"] = artist.strip()
        found = fetch(f"{API}/search?{urllib.parse.urlencode(values)}", timeout)
        candidates += [r for item in (found if isinstance(found, list) else [])
                       if (r := _record(item)) is not None]
    if not candidates and artist.strip():
        found = fetch(f"{API}/search?{urllib.parse.urlencode({'q': f'{artist} {title}'})}", timeout)
        candidates += [r for item in (found if isinstance(found, list) else [])
                       if (r := _record(item)) is not None]
    wanted_title, wanted_artist = _fold(title), _fold(artist)

    def score(record: LyricsRecord) -> float:
        value = SequenceMatcher(None, wanted_title, _fold(record.title)).ratio()
        if wanted_artist:
            value += 0.6 * SequenceMatcher(None, wanted_artist, _fold(record.artist)).ratio()
        if record.has_synced:
            value += 0.5
        elif not record.plain.strip():
            value -= 1.0
        if duration_s > 0 and record.duration_s > 0:
            value -= min(0.6, abs(record.duration_s - duration_s) / 30.0)
        return value

    usable = [c for c in candidates if not c.instrumental and (c.has_synced or c.plain.strip())
              and SequenceMatcher(None, wanted_title, _fold(c.title)).ratio() >= 0.6]
    return max(usable, key=score, default=None)


_STAMP = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")


def parse_lrc(text: str) -> list[tuple[int, str]]:
    """[(début en µs, ligne)] trié ; une ligne vide marque la fin d'un passage chanté."""

    lines: list[tuple[int, str]] = []
    for raw in str(text).splitlines():
        stamps = list(_STAMP.finditer(raw))
        if not stamps:
            continue
        content = _STAMP.sub("", raw).strip()
        content = re.sub(r"<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>", "", content).strip()
        for stamp in stamps:
            fraction = stamp.group(3) or "0"
            micro = int(fraction.ljust(3, "0")[:3]) * 1000
            start = (int(stamp.group(1)) * 60 + int(stamp.group(2))) * 1_000_000 + micro
            lines.append((start, content))
    return sorted(lines, key=lambda item: item[0])


def _words(text: str, start_us: int, end_us: int) -> list[SubtitleWord]:
    """Mots datés en proportion de leur longueur (approximation pour l'effet
    mot par mot : la fiche ne date que les lignes)."""

    tokens = text.split()
    if not tokens:
        return []
    weights = [max(1, len(t)) for t in tokens]
    total = float(sum(weights))
    span = max(1, int((end_us - start_us) * 0.92))
    words, cursor = [], float(start_us)
    for token, weight in zip(tokens, weights):
        length = span * weight / total
        words.append(SubtitleWord(text=token, start_us=int(cursor),
                                  end_us=int(cursor + max(1.0, length))))
        cursor += length
    return words


def cues_from_lines(lines: list[tuple[int, str]], *, to_timeline: Callable[[int], int | None],
                    end_us: int) -> list[SubtitleCue]:
    """Sous-titres depuis des lignes datées dans le temps du fichier de musique.

    ``to_timeline(µs dans le fichier)`` donne le temps dans la séquence, ou None
    si ce moment de la musique n'est pas dans le montage."""

    cues: list[SubtitleCue] = []
    for index, (start, text) in enumerate(lines):
        if not text:
            continue
        following = lines[index + 1][0] if index + 1 < len(lines) else start + 4_000_000
        stop = min(following, start + MAX_LINE_US)
        a, b = to_timeline(start), to_timeline(stop)
        if a is None:
            continue
        if b is None:
            b = end_us                      # la ligne continue après la fin du montage
        b = min(int(b), int(end_us))
        if b - a < MIN_LINE_US:
            continue
        cues.append(SubtitleCue(start_us=int(a), end_us=int(b), text=text,
                                words=_words(text, int(a), int(b))))
    return cues


def _heard_words(cues) -> list[tuple[str, int]]:
    heard: list[tuple[str, int]] = []
    for cue in cues:
        if cue.words:
            heard += [(w, int(word.start_us)) for word in cue.words if (w := _fold(word.text))]
        else:
            tokens = [t for t in _fold(cue.text).split() if t]
            span = max(1, cue.end_us - cue.start_us)
            heard += [(t, int(cue.start_us + span * i / max(1, len(tokens))))
                      for i, t in enumerate(tokens)]
    return heard


def _word_hits(lines: list[str], heard: list[tuple[str, int]]) -> dict[int, dict[int, int]]:
    """{ligne: {rang du mot dans la ligne: temps entendu (µs)}} pour les mots
    des paroles retrouvés dans l'écoute, dans l'ordre (blocs d'au moins 2 mots :
    un mot seul tombe trop souvent au hasard, « je », « la »…)."""

    sung: list[tuple[str, int, int]] = []          # (mot, ligne, rang dans la ligne)
    for number, line in enumerate(lines):
        for rank, token in enumerate(t for t in _fold(line).split() if t):
            sung.append((token, number, rank))
    if not sung or not heard:
        return {}
    matcher = SequenceMatcher(None, [w for w, _n, _r in sung], [w for w, _t in heard],
                              autojunk=False)
    hits: dict[int, dict[int, int]] = {}
    for block in matcher.get_matching_blocks():
        if block.size < 2:
            continue
        for k in range(block.size):
            _word, number, rank = sung[block.a + k]
            hits.setdefault(number, {})[rank] = heard[block.b + k][1]
    return hits


def _line_matches(lines: list[str], heard: list[tuple[str, int]]) -> dict[int, int]:
    """{numéro de ligne: temps entendu de son premier mot reconnu (µs)}."""

    return {number: found[min(found)] for number, found in _word_hits(lines, heard).items()
            if min(found) <= 2}


def _word_duration(heard_cues) -> int:
    lengths = sorted(int(w.end_us) - int(w.start_us) for cue in heard_cues for w in cue.words
                     if int(w.end_us) > int(w.start_us))
    return max(150_000, min(600_000, lengths[len(lengths) // 2])) if lengths else 330_000


def _same_word(a: str, b: str) -> bool:
    """Mots égaux, ou presque (« vitait » entendu pour « vivait »)."""

    if a == b:
        return True
    if len(a) >= 4 and len(b) >= 4:
        return SequenceMatcher(None, a, b).ratio() >= 0.75
    return False


def _line_score(tokens: list[str], heard: list[tuple[str, int]], start: int) -> tuple[int, list]:
    """Mots de la ligne retrouvés dans l'ordre à partir du mot entendu ``start``
    (quelques mots manqués ou ajoutés tolérés) : (nombre, [(rang, temps)])."""

    found: list[tuple[int, int]] = []
    cursor = start
    limit = min(len(heard), start + int(len(tokens) * 1.6) + 2)
    for rank, token in enumerate(tokens):
        for j in range(cursor, min(limit, cursor + 3)):
            if _same_word(token, heard[j][0]):
                found.append((rank, heard[j][1]))
                cursor = j + 1
                break
    return len(found), found


def align_synced(lines: list[tuple[int, str]], heard_cues, *, end_us: int,
                 clamp: Callable[[int], int | None] | None = None) -> tuple[list[SubtitleCue], dict]:
    """V0.16.3 : paroles en ligne calées sur ce qui est réellement chanté.

    1. Décalage global entre la fiche et cette version (−40 s à +40 s) : celui
       qui fait retrouver le plus de mots de chaque ligne près de sa date.
    2. Chaque ligne est cherchée **seulement près de sa date** (±2,5 s) : un
       refrain répété ne peut plus être pris pour un autre (V0.16.2 : 20 lignes
       tassées sur 4 s chez Clément).
    3. Les lignes sans mots entendus suivent l'écart de leurs voisines ; les
       mots reconnus gardent leur moment entendu.
    Rend (sous-titres, résumé pour le diagnostic)."""

    import bisect

    clamp = clamp or (lambda value: int(value))
    sung = [(start, text) for start, text in lines if text]
    tokens = [[t for t in _fold(text).split() if t] for _start, text in sung]
    heard = _heard_words(heard_cues)
    times = [time for _word, time in heard]
    word = _word_duration(heard_cues)
    summary: dict = {"lines": len(sung), "word_ms": round(word / 1000)}

    def window(lo: int, hi: int) -> range:
        return range(bisect.bisect_left(times, lo), bisect.bisect_right(times, hi))

    # 1. Décalage global (pas de 100 ms), puis affiné à 20 ms.
    def global_score(offset: int) -> int:
        total = 0
        for (start, _text), words in zip(sung, tokens):
            here = start + offset
            for rank, token in enumerate(words):            # chaque mot à sa place
                at = here + rank * word
                if any(_same_word(token, heard[j][0]) for j in window(at - 450_000, at + 450_000)):
                    total += 1
        return total

    offset = 0
    if heard:
        candidates = range(-40_000_000, 40_000_001, 100_000)
        offset = max(candidates, key=lambda value: (global_score(value), -abs(value)))
        fine = range(offset - 100_000, offset + 100_001, 20_000)
        offset = max(fine, key=lambda value: (global_score(value), -abs(value - offset)))
    summary["global_offset_ms"] = round(offset / 1000)

    # 2. Chaque ligne près de sa date.
    found_lines: dict[int, list[tuple[int, int]]] = {}
    deltas: dict[int, int] = {}
    for number, ((start, _text), words) in enumerate(zip(sung, tokens)):
        if not words:
            continue
        expected = start + offset
        best = None
        for j in window(expected - 2_500_000, expected + 2_500_000):
            if not any(_same_word(heard[j][0], t) for t in words[:3]):
                continue
            count, found = _line_score(words, heard, j)
            needed = max(2, int(len(words) * 0.4 + 0.5)) if len(words) > 1 else 1
            if count < needed or found[0][0] > 2:
                continue
            begin = found[0][1] - found[0][0] * word
            key = (count, -abs(begin - expected))
            if best is None or key > best[0]:
                best = (key, begin, found)
        if best is not None:
            deltas[number] = int(best[1] - start)
            found_lines[number] = best[2]
    # Écarts aberrants : à plus de 0,8 s de la médiane de leurs voisins.
    numbers = sorted(deltas)
    kept: dict[int, int] = {}
    for index, number in enumerate(numbers):
        around = sorted(deltas[n] for n in numbers[max(0, index - 3):index + 4] if n != number)
        if around and abs(deltas[number] - around[len(around) // 2]) > 800_000:
            continue
        kept[number] = deltas[number]
    summary["heard_lines"] = len(kept)
    known = sorted(kept)

    def delta_for(number: int) -> int:
        if number in kept:
            return kept[number]
        before = [n for n in known if n < number]
        after = [n for n in known if n > number]
        if before and after:
            a, b = before[-1], after[0]
            return int(kept[a] + (kept[b] - kept[a]) * (number - a) / (b - a))
        if before or after:
            return kept[before[-1]] if before else kept[after[0]]
        return offset

    starts = [sung[n][0] + delta_for(n) for n in range(len(sung))]
    for n in range(1, len(starts)):                        # toujours dans l'ordre
        starts[n] = max(starts[n], starts[n - 1] + MIN_LINE_US)
    all_starts = [start for start, _text in lines]
    ends: list[int] = []
    for n, (start, _text) in enumerate(sung):
        position = all_starts.index(start)
        following = all_starts[position + 1] if position + 1 < len(all_starts) else start + 4_000_000
        ends.append(min(following, start + MAX_LINE_US) + delta_for(n))
    cues: list[SubtitleCue] = []
    for n, (_start, text) in enumerate(sung):
        a = clamp(starts[n])
        if a is None:
            continue
        b = ends[n] if n + 1 >= len(sung) else min(ends[n], starts[n + 1])
        b = clamp(b)
        b = int(end_us) if b is None else min(int(b), int(end_us))
        if b - a < MIN_LINE_US:
            continue
        words = _words(text, a, b)
        if n in kept:
            for rank, time in found_lines.get(n, []):       # mots entendus : leur vrai moment
                if rank < len(words) and a <= time < b:
                    length = words[rank].end_us - words[rank].start_us
                    words[rank].start_us, words[rank].end_us = int(time), int(min(b, time + length))
        for k in range(1, len(words)):                       # jamais en arrière
            if words[k].start_us < words[k - 1].start_us:
                words[k].start_us = words[k - 1].start_us
                words[k].end_us = max(words[k].end_us, words[k].start_us + 1)
        cues.append(SubtitleCue(start_us=int(a), end_us=int(b), text=text, words=words))
    if kept:
        values = sorted(round(v / 1000) for v in kept.values())
        summary["median_shift_ms"] = values[len(values) // 2]
        summary["shift_range_ms"] = [values[0], values[-1]]
    return cues, summary


LANGUAGE_WORDS = {
    "fr": "le la les de des et est je tu il elle nous vous on que qui pas une un dans pour avec "
          "mais tout comme sur ce cette mon ma mes ton ta moi toi",
    "en": "the and you i to a of in it is my me your that on for be we all love with this "
          "but don't can what",
    "es": "el la los las de que y en un una es mi tu yo no por con para te me lo como pero",
    "it": "il la di che e un una non per con mi ti io tu sono come ma piu nel della",
    "de": "der die das und ich du nicht ist mit ein eine es wir ihr mein dein auf zu sie",
    "pt": "o a os as de que e em um uma nao eu tu meu minha com para por voce mas como",
}


def lyrics_language(text: str) -> str | None:
    """Langue des paroles d'après les petits mots (pour guider Whisper : une
    chanson française a été prise pour du norvégien chez Clément)."""

    words = _fold(text).split()
    if len(words) < 20:
        return None
    scores = {code: sum(1 for w in words if w in set(vocab.split()))
              for code, vocab in LANGUAGE_WORDS.items()}
    code, best = max(scores.items(), key=lambda item: item[1])
    ordered = sorted(scores.values(), reverse=True)
    if best < 0.12 * len(words) or (len(ordered) > 1 and best < 1.4 * ordered[1]):
        return None
    return code


def offset_from_heard(lines: list[tuple[int, str]], heard_cues) -> int | None:
    """Décalage (µs) à ajouter aux dates de la fiche pour coller à ce fichier,
    d'après ce que Whisper a entendu (médiane sur les lignes reconnues)."""

    texts = [text for _start, text in lines]
    matches = _line_matches(texts, _heard_words(heard_cues))
    deltas = sorted(time - lines[number][0] for number, time in matches.items()
                    if lines[number][1])
    if len(deltas) < 3:
        return None
    return int(deltas[len(deltas) // 2])


def align_plain(plain: str, heard_cues, *, end_us: int) -> list[SubtitleCue]:
    """Paroles sans dates : chaque ligne reconnue prend le temps entendu par
    Whisper ; les lignes entre deux reconnues sont réparties entre elles."""

    texts = [line.strip() for line in str(plain).splitlines() if line.strip()]
    matches = _line_matches(texts, _heard_words(heard_cues))
    known = sorted(matches.items())
    if len(known) < 2:
        return []
    starts: dict[int, int] = {}
    for (n0, t0), (n1, t1) in zip(known, known[1:]):
        if t1 <= t0:
            continue
        for number in range(n0, n1):
            starts[number] = int(t0 + (t1 - t0) * (number - n0) / (n1 - n0))
    last_number, last_time = known[-1]
    starts[last_number] = last_time
    average = max(1_500_000, (known[-1][1] - known[0][1]) // max(1, known[-1][0] - known[0][0]))
    for number in range(last_number + 1, len(texts)):
        starts[number] = last_time + average * (number - last_number)
    first_number, first_time = known[0]
    for number in range(first_number - 1, -1, -1):
        candidate = first_time - average * (first_number - number)
        if candidate < 0:
            break
        starts[number] = candidate
    ordered = sorted(starts.items())
    lines = [(time, texts[number]) for number, time in ordered if time < end_us]
    return cues_from_lines(lines, to_timeline=lambda value: int(value), end_us=end_us)


__all__ = [
    "LyricsRecord", "align_plain", "align_synced", "lyrics_language", "cues_from_lines", "find_lyrics", "guess_song",
    "offset_from_heard", "parse_lrc",
]
