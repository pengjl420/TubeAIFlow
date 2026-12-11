from app.services.narration.english_segments import split_english

import heapq
import re


MIN_CHARS = 600
MAX_CHARS = 1100
MAX_WAV_SECONDS = 300
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002fa1f\U00030000-\U000323af]")
_SENTENCE_END = "。！？!?．.…"
_CLAUSE_END = "，、；：,;:"
_CLOSING = "”’」』）》】\"')]}»"


def split_transcript_lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


def character_count(text: str) -> int:
    return sum(not char.isspace() for char in text)


def valid_segment_length(text: str) -> bool:
    return MIN_CHARS <= character_count(text) <= MAX_CHARS


def _cut_points(text: str) -> tuple[list[int], list[int]]:
    offsets = [index for index, char in enumerate(text) if not char.isspace()]
    offsets.append(len(text))
    priorities = [0]
    previous_meaningful = ""
    for index, offset in enumerate(offsets[:-1]):
        char = text[offset]
        next_offset = offsets[index + 1]
        next_char = text[next_offset:next_offset + 1]
        if char not in _CLOSING:
            previous_meaningful = char
        gap = text[offset + 1:next_offset]
        numeric_separator = (
            char in ".,．，:：" and not gap and offset > 0
            and text[offset - 1].isdigit() and next_char.isdigit()
        )
        if "\n" in gap:
            priority = 0
        elif numeric_separator:
            priority = 3
        elif previous_meaningful in _SENTENCE_END and (not next_char or next_char not in _CLOSING):
            priority = 1
        elif char in _CLAUSE_END:
            priority = 2
        else:
            priority = 3
        priorities.append(priority)
    return offsets, priorities


def plan_transcript(text: str, english_mode: str = "auto") -> tuple[list[str], bool]:
    lines = split_transcript_lines(text)
    if not lines:
        raise ValueError("请粘贴或输入逐字稿")
    if not _HAN.search(text):
        return (split_english(text) if english_mode == "auto" and re.search(r"[A-Za-z]", text) else lines), False

    content = "\n".join(lines)
    offsets, priorities = _cut_points(content)
    total = len(offsets) - 1
    if total < MIN_CHARS:
        raise ValueError(f"中文逐字稿共 {total} 字，请补充至少 {MIN_CHARS - total} 字")
    if MAX_CHARS < total < 2 * MIN_CHARS:
        raise ValueError(
            f"中文逐字稿共 {total} 字，无法切成每段 {MIN_CHARS}～{MAX_CHARS} 字。"
            f"请删减至少 {total - MAX_CHARS} 字，或补充至少 {2 * MIN_CHARS - total} 字"
        )

    # For each endpoint, choose the best reachable previous cut within the length bounds.
    # Prefer fewer hard cuts, then fewer clause cuts, then fewer sentence cuts.
    scores = {0: (0, 0, 0, 0)}
    previous = {}
    candidates = []
    for end in range(MIN_CHARS, total + 1):
        start = end - MIN_CHARS
        if start in scores:
            heapq.heappush(candidates, (scores[start], -start))
        while candidates and -candidates[0][1] < end - MAX_CHARS:
            heapq.heappop(candidates)
        if not candidates:
            continue
        (hard, clause, sentence, count), negative_start = candidates[0]
        priority = priorities[end] if end < total else 0
        scores[end] = (hard + (priority == 3), clause + (priority == 2), sentence + (priority == 1), count + 1)
        previous[end] = -negative_start

    segments = []
    end = total
    while end:
        start = previous[end]
        segments.append(content[offsets[start]:offsets[end]])
        end = start
    return segments[::-1], True


def rebalance_pair(left: str, right: str, left_seconds: float, right_seconds: float) -> tuple[str, str] | None:
    left_count = character_count(left)
    right_count = character_count(right)
    total = left_count + right_count
    # Estimate how many characters fit using each segment's measured speaking rate.
    low = max(MIN_CHARS, total - MAX_CHARS, total - int(MAX_WAV_SECONDS * right_count / right_seconds))
    high = min(MAX_CHARS, total - MIN_CHARS, int(MAX_WAV_SECONDS * left_count / left_seconds))
    if low > high:
        return None
    content = left + right
    offsets, priorities = _cut_points(content)
    target = total * (left_count / left_seconds) / (left_count / left_seconds + right_count / right_seconds)
    cut = min(range(low, high + 1), key=lambda point: (priorities[point], abs(point - target)))
    return content[:offsets[cut]], content[offsets[cut]:]
