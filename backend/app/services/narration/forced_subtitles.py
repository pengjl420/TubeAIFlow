import math
import re
import unicodedata
import wave
from bisect import bisect_right
from collections.abc import Iterable, Sequence
from contextlib import ExitStack, contextmanager, nullcontext
from pathlib import Path
from threading import Lock
from typing import Literal

from app.config import PROJECT_MODELS_DIR
from app.infrastructure import ffmpeg, gpu_resource
from app.services.narration.transcript_segments import MAX_WAV_SECONDS as MAX_AUDIO_SECONDS
from app.services.narration import subtitle_segmenter
from app.shared.time import seconds_to_srt_time


SubtitleMode = Literal["original", "spoken"]
LANGUAGES = {"zh-CN": "Chinese", "en-US": "English", "yue-HK": "Cantonese"}
MODEL_DIR = PROJECT_MODELS_DIR / "Qwen3-ForcedAligner-0.6B"
_alignment_lock = Lock()
_SPOKEN_BREAKS = re.compile(r"[。｡！？!?、；;…—–]|(?<!\d)[.,，．:：]|[.,，．:：](?!\d)")


class AlignmentBusy(RuntimeError):
    pass


@contextmanager
def alignment_slot():
    if not _alignment_lock.acquire(blocking=False):
        raise AlignmentBusy("已有字幕对齐正在运行，请完成后再试")
    try:
        yield
    finally:
        _alignment_lock.release()


@contextmanager
def _load_aligner():
    if not (MODEL_DIR / "model.safetensors").is_file():
        raise RuntimeError(f"找不到字幕对齐模型：{MODEL_DIR}")
    try:
        import torch
        from qwen_asr import Qwen3ForcedAligner
    except ImportError as exc:
        raise RuntimeError("缺少字幕对齐依赖，请安装 backend/requirements-alignment.txt 并重启后端") from exc

    use_cuda = torch.cuda.is_available()
    with gpu_resource.exclusive_gpu("subtitle-alignment") if use_cuda else nullcontext():
        dtype = torch.float32
        if use_cuda:
            dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
        aligner = Qwen3ForcedAligner.from_pretrained(
            str(MODEL_DIR),
            dtype=dtype,
            device_map="cuda:0" if use_cuda else "cpu",
            local_files_only=True,
            attn_implementation="sdpa",
        )
        try:
            yield aligner
        finally:
            if use_cuda:
                aligner.model.to("cpu")
                torch.cuda.empty_cache()


def _spoken_chars(text: str) -> str:
    return "".join(char for char in text if char == "'" or unicodedata.category(char)[0] in "LN")


def _subtitle_chunks(text: str, mode: SubtitleMode) -> list[str]:
    if mode == "original":
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if any(not any(char.isalnum() for char in line) for line in lines):
            raise ValueError("原始分段中的每个非空行都须包含可对齐的文字")
        return lines
    source = " ".join(text.split())
    return [part.strip() for part in _SPOKEN_BREAKS.split(source) if any(char.isalnum() for char in part)]


def _cue_groups(chunks: list[str], items, mode: SubtitleMode, duration: float) -> list[tuple[float, float, str]]:
    if not items or "".join(item.text for item in items) != _spoken_chars(" ".join(chunks)):
        raise ValueError("模型返回的对齐内容与原文不匹配，请检查逐字稿和语言")

    token_ends = []
    for item in items:
        token_ends.append((token_ends[-1] if token_ends else 0) + len(item.text))

    cues = []
    words = []
    char_end = token_start = 0
    for chunk in chunks:
        char_end += len(_spoken_chars(chunk))
        token_end = bisect_right(token_ends, char_end)
        if token_end == token_start or token_ends[token_end - 1] != char_end:
            raise ValueError("模型未能在字幕分段处对齐，请核对逐字稿")
        if mode == "spoken":
            words.extend(subtitle_segmenter.aligned_words(chunk, items[token_start:token_end], _spoken_chars))
        else:
            cues.append((items[token_start].start_time, items[token_end - 1].end_time, chunk))
        token_start = token_end
    return subtitle_segmenter.plan(words, duration) if mode == "spoken" else cues


def audio_duration(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as audio:
            return audio.getnframes() / audio.getframerate()
    except (wave.Error, EOFError):
        return ffmpeg.probe_duration(path)


def _append_srt_blocks(blocks, cues, offset, duration, previous_end, index):
    segment_end = round((offset + duration) * 1000)
    for start, end, content in cues:
        if not math.isfinite(start) or not math.isfinite(end):
            raise ValueError(f"第 {index} 段返回了无效的对齐时间")
        start_ms = min(segment_end - 1, max(previous_end, round((offset + start) * 1000)))
        if start_ms < previous_end:
            raise ValueError(f"第 {index} 段无法生成互不重叠的字幕，请核对音频与原文")
        end_ms = min(segment_end, max(start_ms + 1, round((offset + end) * 1000)))
        blocks.append(
            f"{len(blocks) + 1}\n"
            f"{seconds_to_srt_time(start_ms / 1000)} --> {seconds_to_srt_time(end_ms / 1000)}\n"
            f"{content}"
        )
        previous_end = end_ms
    return previous_end


def spoken_alignment_text(text: str) -> str:
    return " ".join(_subtitle_chunks(text, "spoken"))


def srt_from_spoken_alignment(text: str, items, duration: float) -> str:
    return srt_from_spoken_segments([(text, items, duration)])


def _pause_for(pauses: Sequence[float] | None, index: int) -> float:
    if pauses is None or index >= len(pauses):
        return 0.0
    value = pauses[index]
    return float(value) if isinstance(value, (int, float)) and math.isfinite(value) and value > 0 else 0.0


def srt_from_spoken_segments(sources, pauses: Sequence[float] | None = None) -> str:
    blocks: list[str] = []
    offset = 0.0
    previous_end = 0
    for index, (text, items, duration) in enumerate(sources, start=1):
        chunks = _subtitle_chunks(text, "spoken")
        if not chunks or not items or not math.isfinite(duration) or round(duration * 1000) < 1:
            raise ValueError(f"第 {index} 段没有可用的字幕对齐结果")
        previous_end = _append_srt_blocks(
            blocks, _cue_groups(chunks, items, "spoken", duration), offset, duration, previous_end, index,
        )
        offset += duration + _pause_for(pauses, index - 1)
    if not blocks:
        raise ValueError("没有生成可用的字幕，请核对音频和原文")
    return "\n\n".join(blocks) + "\n"


def generate_srt(
    sources: Iterable[tuple[Path, str]],
    mode: SubtitleMode,
    language: str,
    pauses: Sequence[float] | None = None,
) -> str:
    blocks = []
    offset = 0.0
    previous_end = 0
    aligner = None
    with ExitStack() as stack:
        for index, (path, text) in enumerate(sources, start=1):
            if not path.is_file():
                raise ValueError(f"第 {index} 段音频文件已移动或删除")
            duration = audio_duration(path)
            if not math.isfinite(duration) or not 0 < duration <= MAX_AUDIO_SECONDS:
                raise ValueError(f"第 {index} 段音频须大于 0 秒且不超过 5 分钟")
            chunks = _subtitle_chunks(text, mode)
            if not chunks:
                raise ValueError(f"第 {index} 段文本没有可对齐的文字")
            if aligner is None:
                aligner = stack.enter_context(_load_aligner())
            # Keep punctuation-separated clauses distinct even when the source has no spaces.
            alignment_text = text if mode == "original" else " ".join(chunks)
            items = aligner.align(audio=str(path), text=alignment_text, language=language)[0].items
            previous_end = _append_srt_blocks(
                blocks, _cue_groups(chunks, items, mode, duration), offset, duration, previous_end, index,
            )
            offset += duration + _pause_for(pauses, index - 1)
    if not blocks:
        raise ValueError("没有生成可用的字幕，请核对音频和原文")
    return "\n\n".join(blocks) + "\n"
