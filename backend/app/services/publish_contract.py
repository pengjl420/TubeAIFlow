"""Channel-independent publishing contract and SRT anchoring."""

from __future__ import annotations

import io
import json
import re
from pathlib import Path
from typing import Annotated, Literal

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Chapter(StrictModel):
    cue_order: int = Field(ge=1)
    start_ms: int = Field(ge=0)
    title: Text


class Typography(StrictModel):
    text: Text
    font: Text
    color: Text
    placement: Text


class Concept(StrictModel):
    core_visual_concept: Text
    main_subject: Text
    composition: Text
    lighting_and_color: Text
    typography: Typography
    overall_visual_impact: Text
    avoid: list[Text] = Field(min_length=1)


class Kit(StrictModel):
    schema_version: Literal[1]
    title: Text
    tags: list[Text] = Field(min_length=1, max_length=10)
    description: Text
    subscribe_cta: Text
    chapters: list[Chapter] = Field(min_length=1)
    disclaimer: Text
    pinned_comment: Text
    thumbnail_concept: Concept


def read_starts(srt: bytes) -> list[int]:
    try:
        raw = srt.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeError:
        raise ValueError("请使用 UTF-8 字幕") from None
    stamp = r"(\d{1,2}):([0-5]\d):([0-5]\d)[,.](\d{3})"
    starts = []
    for i, block in enumerate(re.split(r"\n[ \t]*\n+", raw.strip()), 1):
        lines = block.strip().splitlines()
        if lines and lines[0].strip().isdigit():
            lines.pop(0)
        match = (
            re.fullmatch(stamp + r"\s*-->\s*" + stamp + r"(?:\s+.*)?", lines[0].strip())
            if lines
            else None
        )
        if not match or not "".join(lines[1:]).strip() or "-->" in "".join(lines[1:]):
            raise ValueError(f"第 {i} 条字幕格式或内容无效")
        h, m, s, ms, eh, em, es, end = map(int, match.groups())
        start = ((h * 60 + m) * 60 + s) * 1000 + ms
        if start >= ((eh * 60 + em) * 60 + es) * 1000 + end or (starts and start < starts[-1]):
            raise ValueError(f"第 {i} 条字幕时间无效")
        starts.append(start)
    return starts


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("JSON 包含重复字段")
        result[key] = value
    return result


def validate_kit(data: bytes, starts: list[int], quiet: bool) -> dict:
    try:
        raw = json.loads(data.decode("utf-8-sig"), object_pairs_hook=unique_keys)
        kit = Kit.model_validate(raw)
    except ValidationError as exc:
        error = exc.errors()[0]
        loc = error["loc"]
        # Never echo untrusted unknown keys or values into a repair prompt.
        if error["type"] == "extra_forbidden":
            loc = loc[:-1]
        raise ValueError(f"{'/'.join(map(str, loc)) or 'publish_kit'}: {error['type']}") from None
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise ValueError("需要完整 UTF-8 JSON 对象") from None
    if type(raw["schema_version"]) is not int:
        raise ValueError("schema_version 必须是整数 1")
    if len({tag.casefold() for tag in kit.tags}) != len(kit.tags):
        raise ValueError("tags 存在重复项")
    previous = seconds = -1
    for i, ch in enumerate(kit.chapters):
        idx = ch.cue_order - 1
        if (
            idx >= len(starts)
            or idx <= previous
            or (not i and idx != 0)
            or ch.start_ms != (starts[idx] if i else 0)
            or ch.start_ms // 1000 <= seconds
            or len(ch.title.splitlines()) != 1
        ):
            raise ValueError(f"chapters/{i} 请核对字幕顺序、毫秒起点及整秒递增，首章必须为 1 和 0")
        previous, seconds = idx, ch.start_ms // 1000
    t = kit.thumbnail_concept.typography

    def normalized(value):
        return re.sub(r"[\W_]", "", value.casefold())

    if normalized(t.text) == normalized(kit.title):
        raise ValueError("封面文案不可重复完整标题")
    if quiet and (
        t.font != "classic refined serif"
        or t.color not in ("Warm Parchment Ivory", "Soft Stone Cream")
        or not re.fullmatch(
            r"[A-Za-z]+(?:['’-][A-Za-z]+)*(?: [A-Za-z]+(?:['’-][A-Za-z]+)*){1,3}", t.text
        )
    ):
        raise ValueError(
            "typography 需要 2–4 个英文单词、classic refined serif 和指定的象牙白或石色"
        )
    return kit.model_dump()


def _is_safe_child(path: Path, base: Path) -> bool:
    try:
        resolved_base = base.resolve()
        resolved_path = path.resolve()
        if not resolved_path.is_relative_to(resolved_base):
            return False
        cur = path
        while True:
            if cur.is_symlink():
                return False
            if cur == base or cur.parent == cur:
                break
            cur = cur.parent
        return True
    except OSError:
        return False


def artifact(directory: Path, name: str) -> bytes:
    path = directory / "work" / name
    if (
        not _is_safe_child(path, directory)
        or not path.is_file()
        or path.stat().st_nlink != 1
        or not 0 < path.stat().st_size <= (20 if name.endswith(".png") else 2) * 1024**2
    ):
        raise ValueError(f"缺少有效的 work/{name} 文件")
    return path.read_bytes()


def dimensions(data: bytes) -> tuple[int, int]:
    try:
        with Image.open(io.BytesIO(data), formats=["PNG"]) as image:
            w, h = image.size
            if w * 9 != h * 16 or w < 1280 or w * h > 32_000_000 or image.is_animated:
                raise ValueError
            image.verify()
        with Image.open(io.BytesIO(data)) as image:
            image.load()
        return w, h
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        raise ValueError(
            "封面必须是可解码的 16:9 静态 PNG，至少 1280×720，最多 3200 万像素"
        ) from None
