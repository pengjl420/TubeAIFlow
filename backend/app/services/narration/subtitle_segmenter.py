"""Plan spoken cues at boundaries shared by source words and alignment tokens."""
import math
import re
import unicodedata
from dataclasses import dataclass

_HAN = re.compile(r"[\u3400-\u9fff]")
_WORD = re.compile(r"[\u3400-\u9fff]|[^\s\u3400-\u9fff]+")
_LINK = re.compile(r"(?<=\w)['’\-‐‑](?=\w)|(?<=\d)[.,:](?=\d)")
_WEAK_END = {"the", "a", "an", "of", "to", "with", "in", "and", "for", "at", "from"}
_CONNECT = {"and", "but", "while", "because", "which", "when", "that"}


@dataclass
class Word:
    text: str
    start: float
    end: float
    clause: bool


def aligned_words(chunk, items, normalize):
    # Some aligners split a word into pieces or return several words as one item.
    ends = {}
    count = 0
    for i, item in enumerate(items):
        if not math.isfinite(item.start_time) or not math.isfinite(item.end_time):
            raise ValueError("字幕对齐时间无效")
        count += len(item.text)
        ends[count] = i
    count = first = 0
    pending = ""
    for raw in _WORD.findall(chunk):
        size = len(normalize(raw))
        if not size:
            continue
        count += size
        links = {m.start() for m in _LINK.finditer(raw)}
        visible = "".join(c for i, c in enumerate(raw)
                          if i in links or not unicodedata.category(c).startswith("P"))
        pending = _join(pending, visible)
        if count in ends:
            last = ends[count]
            yield Word(pending, items[first].start_time, items[last].end_time, last == len(items) - 1)
            pending = ""
            first = last + 1


def _join(left, right):
    if not left or not right or _HAN.match(left[-1]) or _HAN.match(right):
        return left + right
    return left + " " + right


def _layout(words, width):
    text = ""
    cuts = []
    for word in words:
        if text:
            cuts.append(len(text))
        text = _join(text, word.text)
    if len(text) <= width:
        return text
    options = []
    for cut in cuts:
        left, right = text[:cut], text[cut:].lstrip()
        if max(len(left), len(right)) <= width:
            penalty = 8 if left.split()[-1].lower() in _WEAK_END else 0
            options.append((abs(len(left) - len(right)) + penalty, left + "\n" + right))
    return min(options)[1] if options else None


def plan(words, duration):
    """Minimize total reading and boundary penalties across one audio segment."""
    chinese = any(_HAN.search(w.text) for w in words)
    width, target, speed = (20, 16, 8) if chinese else (42, 54, 18)
    n = len(words)
    costs = [0.0] + [math.inf] * n
    previous = [None] * (n + 1)
    for i, first in enumerate(words):
        if not math.isfinite(costs[i]):
            continue
        text = ""
        pause_cost = 0.0
        for j in range(i, n):
            last = words[j]
            gap = last.start - words[j - 1].end if j > i else 0
            text = _join(text, last.text)
            seconds = last.end - first.start
            if j > i and (len(text) > width * 2 or seconds > 6 or gap >= 1):
                break
            # Prefer a break at a substantial pause unless it strands a short phrase.
            pause_cost += max(0, gap - 0.35) * 10
            layout = _layout(words[i:j + 1], width)
            if not layout and j > i:
                continue
            cost = costs[i] + pause_cost + 2 + 3 * (len(text) / target - 1) ** 2
            cost += 12 * max(0, 1 - seconds) + 0.4 * (seconds - 3) ** 2
            cost += 2 * max(0, len(text) / speed - seconds) ** 2
            if not chinese and j - i < 2:
                cost += 5
            if j + 1 < n:
                nxt = words[j + 1]
                pause = nxt.start - last.end
                if pause < 0:
                    continue
                if not last.clause and pause < 0.5:
                    cost += 1 if pause >= 0.2 or nxt.text.lower() in _CONNECT else 3
                if last.text.lower() in _WEAK_END:
                    cost += 4
            if cost < costs[j + 1]:
                costs[j + 1] = cost
                previous[j + 1] = (i, layout or text)

    cues = []
    limit = duration
    while n:
        if previous[n] is None:
            raise ValueError("无法在有效的对齐时间内切分字幕")
        i, content = previous[n]
        start = max(0, words[i].start)
        end = min(limit, max(start + 1, words[n - 1].end))
        if end - start < 0.1:
            raise ValueError("字幕对齐时间过短，请重新对齐该段")
        cues.append((start, end, content))
        limit = start
        n = i
    return cues[::-1]
