from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal


RoutingMode = Literal["hybrid", "all_pro", "all_flash"]

HERO_WINDOW_MS = 180_000
DEFAULT_ASPECT_RATIO = "16:9"
NEUTRAL_STYLE_PROMPT = (
    "Cinematic Documentary Realism, historically and physically grounded visual storytelling, "
    "tactile natural materials, restrained cinematic color grading, location-motivated natural "
    "lighting, believable human posture and subtle atmosphere, 16:9 widescreen cinematography."
)
NEUTRAL_STYLE_NEGATIVE_PROMPT = (
    "Unreadable text, random letters, subtitles, captions, logos, watermarks, UI elements, "
    "malformed anatomy, extra limbs, deformed hands, plastic skin, excessive HDR, oversaturation, "
    "cartoon, anime, video-game CGI, visual clutter."
)


def format_cue_id(raw: int | str) -> str:
    text = str(raw).strip()
    if re.fullmatch(r"C\d{6,}", text):
        return text
    if text.isdigit():
        return f"C{int(text):06d}"
    return text


def format_shot_id(raw: int | str) -> str:
    text = str(raw).strip()
    if re.fullmatch(r"S\d{6,}", text):
        return text
    if text.isdigit():
        return f"S{int(text):06d}"
    return text


def extract_bible_theme(bible: dict[str, Any]) -> str:
    for key in ("enigma", "burden", "theme", "central_question"):
        val = str(bible.get(key) or "").strip()
        if val:
            return val
    return ""


def extract_bible_palette(bible: dict[str, Any]) -> str:
    palette = str(bible.get("palette") or "").strip()
    if palette:
        return palette
    lighting_arc = bible.get("lighting_arc")
    if isinstance(lighting_arc, list) and lighting_arc:
        return "; ".join(str(item).strip() for item in lighting_arc if str(item).strip())
    if isinstance(lighting_arc, str) and lighting_arc.strip():
        return lighting_arc.strip()
    return ""


def extract_bible_guardrails(bible: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in ("guardrails", "safety"):
        val = str(bible.get(key) or "").strip()
        if val and val not in parts:
            parts.append(val)
    return "\n".join(parts)


def extract_bible_direction(bible: dict[str, Any]) -> str:
    parts: list[str] = []
    direction = str(bible.get("direction") or "").strip()
    if direction:
        parts.append(direction)
    thinkers = bible.get("thinkers")
    if isinstance(thinkers, list) and thinkers:
        parts.append("Historical/Intellectual Context: " + "; ".join(str(t).strip() for t in thinkers if str(t).strip()))
    return "\n".join(parts)


def extract_style_prompts(bible: dict[str, Any], project: dict[str, Any]) -> tuple[str, str]:
    style_prompt = str(project.get("style_prompt") or bible.get("style_prompt") or "").strip()
    style_negative = str(
        project.get("style_negative_prompt") or bible.get("style_negative_prompt") or ""
    ).strip()

    raw_style = str(bible.get("style") or "")
    if raw_style and (not style_prompt or not style_negative):
        pos_match = re.search(
            r"`?style_prompt`?\s*:\s*(.*?)(?=\n\s*[-*]?\s*`?style_negative_prompt`?\s*:|\Z)",
            raw_style,
            flags=re.DOTALL | re.IGNORECASE,
        )
        neg_match = re.search(
            r"`?style_negative_prompt`?\s*:\s*(.*?)(?=\n\s*\(|\Z)",
            raw_style,
            flags=re.DOTALL | re.IGNORECASE,
        )
        if not style_prompt and pos_match:
            style_prompt = _collapse_whitespace(pos_match.group(1))
        if not style_negative and neg_match:
            style_negative = _collapse_whitespace(neg_match.group(1))

    if not style_prompt:
        palette = extract_bible_palette(bible)
        if palette:
            style_prompt = f"{NEUTRAL_STYLE_PROMPT} Lighting progression: {palette}."
        else:
            style_prompt = NEUTRAL_STYLE_PROMPT

    if not style_negative:
        safety = str(bible.get("safety") or "").strip()
        if "no facial or hand performance" in safety.lower():
            style_negative = (
                f"{NEUTRAL_STYLE_NEGATIVE_PROMPT} Close-up facial performance, expressive hand gestures, "
                "moving statues, glowing screens with text."
            )
        else:
            style_negative = NEUTRAL_STYLE_NEGATIVE_PROMPT

    return style_prompt, style_negative


def _collapse_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


@dataclass(slots=True)
class AssetSpec:
    asset_id: str
    entity_id: str
    asset_type: str
    display_name: str
    variant_key: str
    reference_mode: str
    reference_prompt: str = ""
    source_note: str = ""

    def to_compact_dict(self) -> dict[str, str]:
        return {
            "asset_id": self.asset_id,
            "asset_type": self.asset_type,
            "display_name": self.display_name,
            "variant_key": self.variant_key,
            "reference_prompt": self.reference_prompt,
        }


@dataclass(slots=True)
class CueSpec:
    cue_id: str
    cue_order: int
    source_label: str
    start_ms: int
    end_ms: int
    text_original: str


@dataclass(slots=True)
class MiniSequenceSpec:
    index: int
    chapter: int
    title: str
    first: int
    last: int
    start_ms: int
    end_ms: int
    location_anchor: str = ""
    time_and_weather: str = ""
    color_anchor: str = ""
    visual_progression: str = ""
    era_mode: str = ""

    def to_prompt_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "sequence": self.index,
            "chapter": self.chapter,
            "title": self.title,
        }
        if self.location_anchor:
            payload["location_anchor"] = self.location_anchor
        if self.time_and_weather:
            payload["time_and_weather"] = self.time_and_weather
        if self.color_anchor:
            payload["color_anchor"] = self.color_anchor
        if self.visual_progression:
            payload["visual_progression"] = self.visual_progression
        if self.era_mode:
            payload["era_mode"] = self.era_mode
        return payload


@dataclass(slots=True)
class ShotSkeleton:
    shot_id: str
    shot_order: int
    sequence: int
    chapter: int
    start_ms: int
    end_ms: int
    duration_ms: int
    cue_ids: list[str]
    visual_source: str
    reuse_shot_id: str
    priority: str
    shot_size: str
    category: str
    motion_archetype: str
    camera_behavior: str
    ref_assets: list[str]
    hard_anchors: list[str]
    srt_text: str
    review_note: str = ""
    subject: str = ""
    hard_anchor_flag: bool = False
    cognitive_reset: str = ""
    cut_transition: str = ""
    scene_layers: dict[str, str] = field(default_factory=dict)
    secondary_motion: str = ""

    @property
    def is_hero_hook(self) -> bool:
        return self.priority.upper() == "HERO_HOOK" or self.start_ms < HERO_WINDOW_MS

    def to_prompt_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "shot_id": self.shot_id,
            "shot_order": self.shot_order,
            "sequence": self.sequence,
            "duration_ms": self.duration_ms,
            "visual_source": self.visual_source,
            "priority": "HERO_HOOK" if self.is_hero_hook else "STANDARD",
            "shot_size": self.shot_size,
            "motion_archetype": self.motion_archetype,
            "camera_behavior": self.camera_behavior,
            "srt_text": self.srt_text,
        }
        if self.subject:
            payload["subject"] = self.subject
        if self.category:
            payload["category"] = self.category
        if self.cut_transition:
            payload["cut_transition"] = self.cut_transition
        if self.scene_layers:
            payload["scene_layers"] = self.scene_layers
        if self.secondary_motion:
            payload["secondary_motion"] = self.secondary_motion
        if self.reuse_shot_id:
            payload["reuse_shot_id"] = self.reuse_shot_id
        if self.ref_assets:
            payload["ref_assets"] = self.ref_assets
        if self.hard_anchors:
            payload["hard_anchors"] = self.hard_anchors
        elif self.hard_anchor_flag:
            payload["hard_anchor"] = True
        if self.cognitive_reset:
            payload["cognitive_reset"] = self.cognitive_reset
        if self.review_note:
            payload["existing_review_note"] = self.review_note
        return payload


@dataclass(slots=True)
class AuthoredShot:
    shot_id: str
    visual_description: str
    image_prompt: str = ""
    negative_prompt: str = ""
    motion_prompt: str = ""
    review_note: str = ""
    ref_usage_notes: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "shot_id": self.shot_id,
            "visual_description": self.visual_description,
            "image_prompt": self.image_prompt,
            "negative_prompt": self.negative_prompt,
            "motion_prompt": self.motion_prompt,
            "review_note": self.review_note,
            "ref_usage_notes": self.ref_usage_notes,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> AuthoredShot:
        usage_raw = raw.get("ref_usage_notes") or {}
        usage: dict[str, str] = {}
        if isinstance(usage_raw, dict):
            for key, value in usage_raw.items():
                if str(key).strip() and str(value or "").strip():
                    usage[str(key).strip()] = str(value).strip()
        elif isinstance(usage_raw, list):
            for item in usage_raw:
                if isinstance(item, dict) and item.get("asset_id") and item.get("usage_note"):
                    usage[str(item["asset_id"]).strip()] = str(item["usage_note"]).strip()
        return cls(
            shot_id=format_shot_id(raw.get("shot_id", "")),
            visual_description=str(raw.get("visual_description") or "").strip(),
            image_prompt=str(raw.get("image_prompt") or "").strip(),
            negative_prompt=str(raw.get("negative_prompt") or "").strip(),
            motion_prompt=str(raw.get("motion_prompt") or "").strip(),
            review_note=str(raw.get("review_note") or "").strip(),
            ref_usage_notes=usage,
        )


@dataclass(slots=True)
class Stage1Master:
    source_path: Path
    episode_visual_bible: dict[str, Any]
    project_metadata: dict[str, str]
    assets: list[AssetSpec]
    mini_sequences: list[MiniSequenceSpec]
    shots: list[ShotSkeleton]
    cues: list[CueSpec]
    raw_audit: dict[str, Any] = field(default_factory=dict)
    _assets_by_id_cache: dict[str, AssetSpec] | None = field(default=None, init=False, repr=False, compare=False)

    @property
    def assets_by_id(self) -> dict[str, AssetSpec]:
        if self._assets_by_id_cache is None:
            self._assets_by_id_cache = {item.asset_id: item for item in self.assets}
        return self._assets_by_id_cache

    @property
    def shots_by_id(self) -> dict[str, ShotSkeleton]:
        return {item.shot_id: item for item in self.shots}

    @property
    def hero_count(self) -> int:
        return sum(1 for shot in self.shots if shot.is_hero_hook)

    @property
    def bound_asset_links(self) -> int:
        valid = self.assets_by_id
        return sum(
            sum(1 for aid in shot.ref_assets if aid in valid)
            for shot in self.shots
            if shot.visual_source == "generate_image"
        )

    def has_verified_source_sha256(self, srt_path: Path | None = None) -> bool:
        if srt_path and srt_path.is_file():
            return True
        return bool(re.fullmatch(r"[0-9a-f]{64}", self.project_metadata.get("source_sha256", "")))

    def resolved_project_metadata(
        self,
        *,
        project_title: str | None = None,
        srt_path: Path | None = None,
        aspect_ratio: str | None = None,
        style_prompt: str | None = None,
        style_negative_prompt: str | None = None,
    ) -> dict[str, str]:
        meta = dict(self.project_metadata)
        meta["schema_version"] = "tubeaifolw.storyboard.v1"
        if project_title and project_title.strip():
            meta["project_title"] = project_title.strip()
        elif not meta.get("project_title", "").strip():
            theme = extract_bible_theme(self.episode_visual_bible)
            meta["project_title"] = theme[:80] if theme else self.source_path.stem

        if aspect_ratio and aspect_ratio.strip():
            meta["aspect_ratio"] = aspect_ratio.strip()
        elif not meta.get("aspect_ratio", "").strip():
            meta["aspect_ratio"] = DEFAULT_ASPECT_RATIO

        if style_prompt and style_prompt.strip():
            meta["style_prompt"] = style_prompt.strip()
        if style_negative_prompt and style_negative_prompt.strip():
            meta["style_negative_prompt"] = style_negative_prompt.strip()

        if srt_path and srt_path.is_file():
            raw_bytes = srt_path.read_bytes()
            meta["source_kind"] = "srt_file"
            meta["source_name"] = srt_path.name
            meta["source_sha256"] = hashlib.sha256(raw_bytes).hexdigest()
        else:
            meta.setdefault("source_kind", "srt_file")
            if not meta.get("source_name", "").strip():
                meta["source_name"] = f"{self.source_path.stem}.srt"
            if not re.fullmatch(r"[0-9a-f]{64}", meta.get("source_sha256", "")):
                joined = "\n".join(
                    f"{cue.cue_order}|{cue.start_ms}|{cue.end_ms}|{cue.text_original}"
                    for cue in self.cues
                ).replace("\r\n", "\n").replace("\r", "\n")
                meta["source_sha256"] = hashlib.sha256(joined.encode("utf-8")).hexdigest()

        return meta


@dataclass(slots=True)
class BatchPlan:
    batch_index: int
    tier: Literal["pro", "flash"]
    is_hero_batch: bool
    sequence_titles: list[str]
    shots: list[ShotSkeleton]

    @property
    def batch_id(self) -> str:
        return f"batch_{self.batch_index:02d}"

    @property
    def first_shot_id(self) -> str:
        return self.shots[0].shot_id

    @property
    def last_shot_id(self) -> str:
        return self.shots[-1].shot_id

    def referenced_assets(self, master: Stage1Master) -> list[AssetSpec]:
        by_id = master.assets_by_id
        seen: set[str] = set()
        result: list[AssetSpec] = []
        for shot in self.shots:
            for asset_id in shot.ref_assets:
                if asset_id not in seen and asset_id in by_id:
                    seen.add(asset_id)
                    result.append(by_id[asset_id])
        return result

    def sequence_specs(self, master: Stage1Master) -> list[dict[str, Any]]:
        by_index = {seq.index: seq for seq in master.mini_sequences}
        seen: set[int] = set()
        result: list[dict[str, Any]] = []
        for shot in self.shots:
            if shot.sequence in seen:
                continue
            seen.add(shot.sequence)
            seq = by_index.get(shot.sequence)
            if seq is not None:
                result.append(seq.to_prompt_dict())
            else:
                result.append({"sequence": shot.sequence, "chapter": shot.chapter, "title": f"Sequence {shot.sequence}"})
        return result


def load_stage1_master(path: str | Path) -> Stage1Master:
    source_path = Path(path).expanduser().resolve()
    if not source_path.is_file():
        raise FileNotFoundError(f"找不到 stage1_master.json 文件：{source_path}")
    try:
        raw = json.loads(source_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"无法解析 JSON 文件 {source_path.name}：{exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError("stage1_master.json 顶层必须是 JSON 对象")

    bible = raw.get("episode_visual_bible") or {}
    if not isinstance(bible, dict):
        bible = {}
    project_raw = raw.get("project") or {}
    if not isinstance(project_raw, dict):
        project_raw = {}

    style_prompt, style_negative = extract_style_prompts(bible, project_raw)
    project_metadata = {
        "schema_version": "tubeaifolw.storyboard.v1",
        "project_title": str(project_raw.get("project_title") or "").strip(),
        "source_kind": str(project_raw.get("source_kind") or "srt_file").strip() or "srt_file",
        "source_name": str(project_raw.get("source_name") or "").strip(),
        "source_sha256": str(project_raw.get("source_sha256") or "").strip().lower(),
        "aspect_ratio": str(project_raw.get("aspect_ratio") or DEFAULT_ASPECT_RATIO).strip(),
        "style_prompt": style_prompt,
        "style_negative_prompt": style_negative,
    }

    cues_raw = raw.get("cues") or []
    if not isinstance(cues_raw, list) or not cues_raw:
        raise ValueError("stage1_master.json 缺少有效的 cues 列表")
    cues: list[CueSpec] = []
    cue_text_by_id: dict[str, str] = {}
    for idx, item in enumerate(cues_raw, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"cues 第 {idx} 项必须是对象")
        raw_cue_id = item.get("cue_id")
        cue_id = format_cue_id(idx if raw_cue_id is None else raw_cue_id)
        cue_order = _require_int(item.get("cue_order", idx), f"cues[{idx}].cue_order")
        source_label = str(item.get("source_label") if item.get("source_label") is not None else cue_order)
        start_ms = _require_int(item.get("start_ms"), f"cues[{idx}].start_ms")
        end_ms = _require_int(item.get("end_ms"), f"cues[{idx}].end_ms")
        text = str(item.get("text_original") or "").replace("\r\n", "\n").replace("\r", "\n")
        cue = CueSpec(
            cue_id=cue_id,
            cue_order=cue_order,
            source_label=source_label,
            start_ms=start_ms,
            end_ms=end_ms,
            text_original=text,
        )
        cues.append(cue)
        cue_text_by_id[cue_id] = text

    assets_raw = raw.get("assets") or []
    if not isinstance(assets_raw, list):
        raise ValueError("stage1_master.json 的 assets 必须是数组")
    assets: list[AssetSpec] = []
    for idx, item in enumerate(assets_raw, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"assets 第 {idx} 项必须是对象")
        assets.append(
            AssetSpec(
                asset_id=_require_str(item.get("asset_id"), f"assets[{idx}].asset_id"),
                entity_id=_require_str(item.get("entity_id"), f"assets[{idx}].entity_id"),
                asset_type=_require_str(item.get("asset_type"), f"assets[{idx}].asset_type"),
                display_name=_require_str(item.get("display_name"), f"assets[{idx}].display_name"),
                variant_key=_require_str(item.get("variant_key"), f"assets[{idx}].variant_key"),
                reference_mode=str(item.get("reference_mode") or "generate").strip(),
                reference_prompt=str(item.get("reference_prompt") or "").strip(),
                source_note=str(item.get("source_note") or "").strip(),
            )
        )

    sequences_raw = raw.get("mini_sequences") or []
    if not isinstance(sequences_raw, list):
        raise ValueError("stage1_master.json 的 mini_sequences 必须是数组")
    mini_sequences: list[MiniSequenceSpec] = []
    for idx, item in enumerate(sequences_raw, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"mini_sequences 第 {idx} 项必须是对象")
        raw_seq_index = item.get("sequence") if item.get("sequence") is not None else item.get("index")
        seq_index = _require_int(raw_seq_index, f"mini_sequences[{idx}].index") if raw_seq_index is not None else idx
        mini_sequences.append(
            MiniSequenceSpec(
                index=seq_index,
                chapter=_require_int(item.get("chapter") or 1, f"mini_sequences[{idx}].chapter"),
                title=str(item.get("title") or f"Sequence {idx}").strip(),
                first=_require_int(item.get("first") or 1, f"mini_sequences[{idx}].first"),
                last=_require_int(item.get("last") or 1, f"mini_sequences[{idx}].last"),
                start_ms=_require_int(item.get("start_ms") or 0, f"mini_sequences[{idx}].start_ms"),
                end_ms=_require_int(item.get("end_ms") or 0, f"mini_sequences[{idx}].end_ms"),
                location_anchor=str(item.get("location_anchor") or "").strip(),
                time_and_weather=str(item.get("time_and_weather") or "").strip(),
                color_anchor=str(item.get("color_anchor") or "").strip(),
                visual_progression=str(item.get("visual_progression") or "").strip(),
                era_mode=str(item.get("era_mode") or "").strip(),
            )
        )

    shots_raw = raw.get("shots") or []
    if not isinstance(shots_raw, list) or not shots_raw:
        raise ValueError("stage1_master.json 缺少有效的 shots 列表")
    shots: list[ShotSkeleton] = []
    for idx, item in enumerate(shots_raw, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"shots 第 {idx} 项必须是对象")
        raw_shot_id = item.get("shot_id")
        shot_id = format_shot_id(idx if raw_shot_id is None else raw_shot_id)
        shot_order = _require_int(item.get("shot_order", idx), f"shots[{idx}].shot_order")
        start_ms = _require_int(item.get("start_ms"), f"shots[{idx}].start_ms")
        end_ms = _require_int(item.get("end_ms"), f"shots[{idx}].end_ms")
        raw_dur = item.get("duration_ms")
        duration_ms = _require_int(raw_dur, f"shots[{idx}].duration_ms") if raw_dur is not None else (end_ms - start_ms)
        raw_cue_ids = item.get("cue_ids") or []
        if not isinstance(raw_cue_ids, list):
            raise ValueError(f"shots[{idx}].cue_ids 必须是数组")
        cue_ids = [format_cue_id(cid) for cid in raw_cue_ids]
        srt_text = str(item.get("srt_text") or item.get("anchor_context") or "").strip()
        if not srt_text and cue_ids:
            srt_text = " ".join(
                cue_text_by_id.get(cid, "").replace("\n", " ").strip() for cid in cue_ids
            ).strip()
        visual_source = str(item.get("visual_source") or "generate_image").strip()
        reuse_shot_id = format_shot_id(item["reuse_shot_id"]) if item.get("reuse_shot_id") else ""
        priority = str(item.get("priority") or ("HERO_HOOK" if start_ms < HERO_WINDOW_MS else "STANDARD")).strip()

        raw_refs = item.get("ref_assets")
        if not raw_refs:
            raw_refs = item.get("asset_ids")
        if not raw_refs:
            raw_refs = item.get("reference_assets")
        if raw_refs is not None and not isinstance(raw_refs, list):
            raise ValueError(f"shots[{idx}].ref_assets 必须是数组")
        ref_assets = [str(a).strip() for a in (raw_refs or []) if str(a).strip()]

        raw_anchors = item.get("hard_anchors")
        if isinstance(raw_anchors, list):
            hard_anchors = [str(a).strip() for a in raw_anchors if str(a).strip()]
        else:
            hard_anchors = []
        hard_anchor_flag = bool(item.get("hard_anchor")) if not hard_anchors else True

        raw_layers = item.get("scene_layers")
        scene_layers: dict[str, str] = {}
        if isinstance(raw_layers, dict):
            for layer_key in ("foreground", "midground", "background"):
                layer_val = str(raw_layers.get(layer_key) or "").strip()
                if layer_val:
                    scene_layers[layer_key] = layer_val

        shots.append(
            ShotSkeleton(
                shot_id=shot_id,
                shot_order=shot_order,
                sequence=_require_int(item.get("sequence") or 1, f"shots[{idx}].sequence"),
                chapter=_require_int(item.get("chapter") or 1, f"shots[{idx}].chapter"),
                start_ms=start_ms,
                end_ms=end_ms,
                duration_ms=duration_ms,
                cue_ids=cue_ids,
                visual_source=visual_source,
                reuse_shot_id=reuse_shot_id,
                priority=priority,
                shot_size=str(item.get("shot_size") or "MS").strip(),
                category=str(item.get("category") or "").strip(),
                motion_archetype=str(item.get("motion_archetype") or "HUMAN_ACTION").strip(),
                camera_behavior=str(item.get("camera_behavior") or "TRIPOD").strip(),
                ref_assets=ref_assets,
                hard_anchors=hard_anchors,
                srt_text=srt_text,
                review_note=str(item.get("review_note") or "").strip(),
                subject=str(item.get("subject") or "").strip(),
                hard_anchor_flag=hard_anchor_flag,
                cognitive_reset=str(item.get("cognitive_reset") or "").strip(),
                cut_transition=str(item.get("cut_transition") or "").strip(),
                scene_layers=scene_layers,
                secondary_motion=str(item.get("secondary_motion") or "").strip(),
            )
        )

    shots.sort(key=lambda s: s.shot_order)
    cues.sort(key=lambda c: c.cue_order)

    master = Stage1Master(
        source_path=source_path,
        episode_visual_bible=bible,
        project_metadata=project_metadata,
        assets=assets,
        mini_sequences=mini_sequences,
        shots=shots,
        cues=cues,
        raw_audit=raw.get("audit") or {},
    )
    validate_stage1_structure(master)
    return master


MAX_STAGE1_DURATION_MS = 15_000


def _require_int(value: Any, field_name: str) -> int:
    if value is None or isinstance(value, bool):
        raise ValueError(f"字段 {field_name} 缺失或不是有效整数")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"字段 {field_name} 不是有效整数：{value!r}") from exc


def _require_str(value: Any, field_name: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"字段 {field_name} 不能为空")
    return text


def validate_stage1_structure(master: Stage1Master) -> None:
    """Pre-validate structural invariants required by parse_shot_book() before spending LLM tokens."""
    if [s.shot_order for s in master.shots] != list(range(1, len(master.shots) + 1)):
        raise ValueError("shots.shot_order 必须从 1 连续编号")
    if [c.cue_order for c in master.cues] != list(range(1, len(master.cues) + 1)):
        raise ValueError("cues.cue_order 必须从 1 连续编号")

    cues_by_id: dict[str, CueSpec] = {}
    for cue in master.cues:
        if cue.cue_id in cues_by_id:
            raise ValueError(f"原始字幕 cue_id 重复：{cue.cue_id}")
        if cue.start_ms < 0 or cue.end_ms <= cue.start_ms:
            raise ValueError(f"{cue.cue_id} 的起止时间无效（start_ms={cue.start_ms}, end_ms={cue.end_ms}）")
        if cue.end_ms - cue.start_ms > MAX_STAGE1_DURATION_MS:
            raise ValueError(f"{cue.cue_id} 的时长超过 {MAX_STAGE1_DURATION_MS:,} ms")
        cues_by_id[cue.cue_id] = cue

    shots_by_id: dict[str, ShotSkeleton] = {}
    for shot in master.shots:
        if shot.shot_id in shots_by_id:
            raise ValueError(f"镜头 shot_id 重复：{shot.shot_id}")
        if shot.start_ms < 0 or shot.end_ms <= shot.start_ms:
            raise ValueError(f"{shot.shot_id} 的起止时间无效（start_ms={shot.start_ms}, end_ms={shot.end_ms}）")
        if shot.end_ms - shot.start_ms > MAX_STAGE1_DURATION_MS:
            raise ValueError(f"{shot.shot_id} 的时长超过 {MAX_STAGE1_DURATION_MS:,} ms")
        if shot.duration_ms != shot.end_ms - shot.start_ms:
            raise ValueError(f"{shot.shot_id} 的 duration_ms 与起止时间不一致")
        shots_by_id[shot.shot_id] = shot

    linked_cues: set[str] = set()
    for shot in master.shots:
        if shot.visual_source == "reuse_shot":
            target = shots_by_id.get(shot.reuse_shot_id)
            if not target or target.shot_order >= shot.shot_order or target.visual_source == "reuse_shot":
                raise ValueError(f"{shot.shot_id} 的 reuse_shot_id 必须指向更早的非复用镜头")
        elif shot.visual_source not in {"generate_image", "source_asset"}:
            raise ValueError(f"{shot.shot_id} 的 visual_source 无效：{shot.visual_source}")
        if not shot.cue_ids:
            raise ValueError(f"{shot.shot_id} 未关联任何原始字幕 cue_ids")
        for cid in shot.cue_ids:
            if cid not in cues_by_id:
                raise ValueError(f"{shot.shot_id} 引用了不存在的字幕 {cid}")
            linked_cues.add(cid)

    unlinked = set(cues_by_id) - linked_cues
    if unlinked:
        sample = ", ".join(sorted(unlinked)[:5])
        raise ValueError(f"存在未关联到任何镜头的原始字幕：{sample}")


def plan_batches(
    master: Stage1Master,
    *,
    batch_size: int = 15,
    routing_mode: RoutingMode = "hybrid",
) -> list[BatchPlan]:
    """Group shots along mini-sequence boundaries while isolating HERO_HOOK shots into Pro batches."""
    batch_size = max(1, min(batch_size, 30))
    seq_title_map = {seq.index: f"Ch{seq.chapter}: {seq.title}" for seq in master.mini_sequences}

    segments: list[tuple[bool, int, list[ShotSkeleton]]] = []
    for shot in master.shots:
        is_hero = shot.is_hero_hook
        if segments and segments[-1][0] == is_hero and segments[-1][1] == shot.sequence:
            segments[-1][2].append(shot)
        else:
            segments.append((is_hero, shot.sequence, [shot]))

    raw_batches: list[tuple[bool, list[str], list[ShotSkeleton]]] = []
    for is_hero, seq_idx, seg_shots in segments:
        title = seq_title_map.get(seq_idx, f"Sequence {seq_idx}")
        chunks = [seg_shots[i : i + batch_size] for i in range(0, len(seg_shots), batch_size)]
        for chunk in chunks:
            if (
                raw_batches
                and raw_batches[-1][0] == is_hero
                and len(raw_batches[-1][2]) + len(chunk) <= batch_size
            ):
                if title not in raw_batches[-1][1]:
                    raw_batches[-1][1].append(title)
                raw_batches[-1][2].extend(chunk)
            else:
                raw_batches.append((is_hero, [title], list(chunk)))

    plans: list[BatchPlan] = []
    for idx, (is_hero, titles, batch_shots) in enumerate(raw_batches, start=1):
        if routing_mode == "all_pro":
            tier: Literal["pro", "flash"] = "pro"
        elif routing_mode == "all_flash":
            tier = "flash"
        else:
            tier = "pro" if is_hero else "flash"
        plans.append(
            BatchPlan(
                batch_index=idx,
                tier=tier,
                is_hero_batch=is_hero,
                sequence_titles=titles,
                shots=batch_shots,
            )
        )
    return plans
