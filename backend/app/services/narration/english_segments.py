"""Paragraph-aware planning for English narration."""
import re

_WORD = re.compile(r"(?:[A-Za-z]\.){2,}|\d+(?:[.,]\d+)+|[^\W_]+(?:['’-][^\W_]+)*", re.UNICODE)
_PARAGRAPH = re.compile(r"\n(?:[^\S\n]*\n)+")
_ABBREVIATION = re.compile(r"(?:\b(?:Mr|Mrs|Ms|Dr|Prof|Sr|Jr|St|vs|etc)|(?:\b[A-Za-z]\.)+[A-Za-z])\.$", re.I)


def word_count(text: str) -> int:
    return sum(1 for _ in _WORD.finditer(text))


def split_english(text: str, maximum: int | None = None) -> list[str]:
    minimum = 250 if maximum is None else maximum * 0.7
    if maximum is None:
        maximum = 400
    paragraphs = _PARAGRAPH.split(text.strip().replace("\r\n", "\n").replace("\r", "\n"))
    content = "\n\n".join(" ".join(p.split()) for p in paragraphs)
    words = list(_WORD.finditer(content))
    if len(words) <= maximum:
        return [content]

    # Rank each cut by how much original structure it breaks.
    offsets = [0]
    ranks = [0]
    for left, right in zip(words, words[1:]):
        gap = content[left.end():right.start()]
        space = re.search(r"\s", gap)
        cut = left.end() + space.start() if space else right.start()
        ending = content[max(0, cut - 32):cut].rstrip("”’\")']")
        if "\n\n" in gap:
            rank = 0
        elif ending.endswith(("!", "?", ".")) and not _ABBREVIATION.search(ending) and space:
            rank = 1
        elif ending.endswith((";", ":", ",")):
            rank = 2
        else:
            rank = 3
        offsets.append(cut)
        ranks.append(rank)
    offsets.append(len(content))
    ranks.append(0)

    target = maximum * 0.85
    scores = [(0, 0, 0, 0, 0.0)]
    previous = [0]
    for end in range(1, len(offsets)):
        best = None
        for start in range(max(0, end - maximum), end):
            hard, clause, sentence, short, deviation = scores[start]
            rank = ranks[start]
            size = end - start
            score = (hard + (rank == 3), clause + (rank == 2), sentence + (rank == 1),
                     short + (size < minimum), deviation + (size - target) ** 2)
            if best is None or score < best:
                best, predecessor = score, start
        scores.append(best)
        previous.append(predecessor)
    parts = []
    end = len(words)
    while end:
        start = previous[end]
        parts.append(content[offsets[start]:offsets[end]].strip())
        end = start
    return parts[::-1]
