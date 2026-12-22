#!/usr/bin/env python3
"""Standalone Stage 1 master JSON hard-gate validator.

Zero third-party dependencies so it can be:
1. Imported directly by TubeAiFolw backend for authoritative post-CLI verification.
2. Copied into each CLI sandbox (`tools/validate_stage1.py`) for self-checking.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any


HERO_WINDOW_MS = 180_000
MIN_SHOT_MS = 5_000
MAX_SHOT_MS = 10_000
VALID_SHOT_SIZES = {"MACRO", "CU", "MS", "WS", "AERIAL", "OTS", "LOW_ANGLE"}
STATIC_CAMERA_BEHAVIORS = {"TRIPOD", "LOCKED", "STATIC", "FIXED", "LOCKED_OFF", "LOCKED-OFF"}
_SRT_TIME_RE = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})"
)


def _to_ms(h: str, m: str, s: str, ms: str) -> int:
    return ((int(h) * 3600 + int(m) * 60 + int(s)) * 1000) + int(ms)


def parse_srt_cues(srt_path: Path) -> list[dict[str, Any]]:
    raw = srt_path.read_text(encoding="utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    blocks = [b.strip() for b in re.split(r"\n{2,}", raw.strip()) if b.strip()]
    cues: list[dict[str, Any]] = []
    for block in blocks:
        lines = [line.strip() for line in block.split("\n") if line.strip()]
        if len(lines) < 2:
            continue
        time_idx = -1
        match = None
        for idx, line in enumerate(lines[:2]):
            m = _SRT_TIME_RE.search(line)
            if m:
                time_idx = idx
                match = m
                break
        if match is None:
            continue
        start_ms = _to_ms(*match.groups()[:4])
        end_ms = _to_ms(*match.groups()[4:])
        text = " ".join(lines[time_idx + 1 :]).strip()
        order = len(cues) + 1
        cues.append(
            {
                "cue_id": f"C{order:06d}",
                "cue_order": order,
                "start_ms": start_ms,
                "end_ms": end_ms,
                "text_original": text,
            }
        )
    return cues


def _norm_cue_id(raw: Any) -> str:
    text = str(raw).strip()
    if re.fullmatch(r"C\d{6,}", text):
        return text
    if text.isdigit():
        return f"C{int(text):06d}"
    return text


def _norm_shot_id(raw: Any) -> str:
    text = str(raw).strip()
    if re.fullmatch(r"S\d{6,}", text):
        return text
    if text.isdigit():
        return f"S{int(text):06d}"
    return text


def validate_stage1_file(stage1_path: Path, srt_path: Path | None = None) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []

    if not stage1_path.is_file():
        return {
            "passed": False,
            "errors": [f"MISSING_STAGE1_JSON: 文件不存在 {stage1_path}"],
            "warnings": [],
            "stats": {},
        }

    try:
        raw = json.loads(stage1_path.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        return {
            "passed": False,
            "errors": [f"INVALID_JSON: 无法解析 stage1_master.json：{exc}"],
            "warnings": [],
            "stats": {},
        }

    if not isinstance(raw, dict):
        return {
            "passed": False,
            "errors": ["INVALID_ROOT: stage1_master.json 顶层必须是 JSON 对象"],
            "warnings": [],
            "stats": {},
        }

    shots = raw.get("shots")
    cues = raw.get("cues")
    assets = raw.get("assets") or []

    if not isinstance(shots, list) or not shots:
        errors.append("MISSING_SHOTS: shots 数组不能为空")
        shots = []
    if not isinstance(cues, list) or not cues:
        errors.append("MISSING_CUES: cues 数组不能为空")
        cues = []
    if not isinstance(assets, list):
        errors.append("INVALID_ASSETS: assets 必须是数组")
        assets = []

    asset_ids: set[str] = set()
    for idx, asset in enumerate(assets):
        if not isinstance(asset, dict):
            errors.append(f"INVALID_ASSET[{idx}]: 必须是对象")
            continue
        aid = str(asset.get("asset_id") or "").strip()
        if not aid:
            errors.append(f"MISSING_ASSET_ID[{idx}]: 缺少 asset_id")
        else:
            asset_ids.add(aid)

    # Check cues against SRT if provided
    srt_cues: list[dict[str, Any]] = []
    if srt_path is not None and srt_path.is_file():
        srt_cues = parse_srt_cues(srt_path)
        if srt_cues and len(cues) != len(srt_cues):
            errors.append(
                f"CUE_COUNT_MISMATCH: stage1 cues 数量 ({len(cues)}) 与 SRT 字幕条数 ({len(srt_cues)}) 不一致"
            )

    declared_cue_ids: set[str] = set()
    for idx, cue in enumerate(cues):
        if not isinstance(cue, dict):
            errors.append(f"INVALID_CUE[{idx}]: 必须是对象")
            continue
        cid = _norm_cue_id(cue.get("cue_id") or cue.get("cue_order") or (idx + 1))
        if cid in declared_cue_ids:
            errors.append(f"DUPLICATE_CUE_ID: {cid}")
        declared_cue_ids.add(cid)

    seen_shot_ids: dict[str, dict[str, Any]] = {}
    covered_cue_ids: list[str] = []
    reuse_counts: dict[str, int] = {}
    reuse_total = 0
    hero_count = 0
    prev_end_ms: int | None = None
    camera_behavior_count = 0
    static_camera_count = 0
    recent_moving_cams: list[str] = []
    consecutive_same_moving_cam = 0

    for idx, shot in enumerate(shots):
        if not isinstance(shot, dict):
            errors.append(f"INVALID_SHOT[{idx}]: 必须是对象")
            continue
        sid = _norm_shot_id(shot.get("shot_id") or shot.get("shot_order") or (idx + 1))
        if sid in seen_shot_ids:
            errors.append(f"DUPLICATE_SHOT_ID: {sid}")

        try:
            start_ms = int(shot["start_ms"])
            end_ms = int(shot["end_ms"])
        except (KeyError, TypeError, ValueError):
            errors.append(f"INVALID_TIMING[{sid}]: start_ms / end_ms 必须是整数毫秒")
            continue

        duration_ms = end_ms - start_ms
        if duration_ms <= 0:
            errors.append(f"NON_POSITIVE_DURATION[{sid}]: duration_ms={duration_ms}")
        elif duration_ms > MAX_SHOT_MS:
            errors.append(f"SHOT_OVER_10S[{sid}]: duration_ms={duration_ms} 超过 LTX 2.5 上限 {MAX_SHOT_MS}ms")
        elif duration_ms < MIN_SHOT_MS and idx < len(shots) - 1:
            warnings.append(f"SHOT_UNDER_5S[{sid}]: duration_ms={duration_ms}")

        if idx == 0 and start_ms != 0:
            warnings.append(f"TIMELINE_START_OFFSET: 首个镜头 start_ms={start_ms}（建议从 0ms 开始）")
        if prev_end_ms is not None and start_ms != prev_end_ms:
            if start_ms < prev_end_ms:
                errors.append(f"TIMELINE_OVERLAP[{sid}]: start_ms={start_ms} < prev_end_ms={prev_end_ms}")
            elif start_ms - prev_end_ms > 50:
                warnings.append(f"TIMELINE_GAP[{sid}]: gap={start_ms - prev_end_ms}ms")
        prev_end_ms = end_ms

        visual_source = str(shot.get("visual_source") or "generate_image").strip()
        is_hero = start_ms < HERO_WINDOW_MS or str(shot.get("priority") or "").upper() == "HERO_HOOK"
        if is_hero:
            hero_count += 1
            if visual_source == "reuse_shot":
                errors.append(f"HERO_REUSE_FORBIDDEN[{sid}]: 前3分钟 (0-180s) 禁止使用 reuse_shot")

        shot_size = str(shot.get("shot_size") or "").strip().upper()
        if shot_size and shot_size not in VALID_SHOT_SIZES:
            warnings.append(f"NON_STANDARD_SHOT_SIZE[{sid}]: {shot_size}")

        cam_behavior = str(shot.get("camera_behavior") or "").strip().upper()
        if cam_behavior:
            camera_behavior_count += 1
            if cam_behavior in STATIC_CAMERA_BEHAVIORS:
                static_camera_count += 1
                recent_moving_cams.clear()
            else:
                recent_moving_cams.append(cam_behavior)
                if len(recent_moving_cams) >= 3 and len(set(recent_moving_cams[-3:])) == 1:
                    consecutive_same_moving_cam += 1

        if visual_source == "reuse_shot":
            reuse_total += 1
            target_id = _norm_shot_id(shot.get("reuse_shot_id") or "")
            if not target_id or target_id not in seen_shot_ids:
                errors.append(f"INVALID_REUSE_TARGET[{sid}]: reuse_shot_id={target_id!r} 必须指向更早的镜头")
            else:
                if str(seen_shot_ids[target_id].get("visual_source") or "generate_image") == "reuse_shot":
                    errors.append(f"REUSE_CHAIN[{sid}]: 不允许链式复用 {target_id}")
                reuse_counts[target_id] = reuse_counts.get(target_id, 0) + 1
                if reuse_counts[target_id] > 1:
                    errors.append(f"IMAGE_REUSE_LIMIT_EXCEEDED[{target_id}]: 单张底图最多复用 1 次（总计 2 个镜头）")
        else:
            ref_assets = shot.get("ref_assets") or []
            if isinstance(ref_assets, list):
                for aid in ref_assets:
                    aid_str = str(aid).strip()
                    if aid_str and aid_str not in asset_ids:
                        errors.append(f"UNKNOWN_ASSET_REF[{sid}]: 引用了未定义的资产 {aid_str}")

        shot_cues = shot.get("cue_ids") or shot.get("cues") or []
        if isinstance(shot_cues, list):
            for c in shot_cues:
                covered_cue_ids.append(_norm_cue_id(c))

        seen_shot_ids[sid] = shot

    if declared_cue_ids:
        covered_set = set(covered_cue_ids)
        missing = sorted(declared_cue_ids - covered_set)
        if missing:
            errors.append(
                f"UNCOVERED_CUES: 有 {len(missing)} 条字幕未被任何镜头覆盖（示例：{', '.join(missing[:5])}）"
            )
        extra = sorted(covered_set - declared_cue_ids)
        if extra:
            errors.append(
                f"UNKNOWN_CUE_MAPPING: 镜头引用了未声明的字幕 cue_id（示例：{', '.join(extra[:5])}）"
            )
        if len(covered_cue_ids) != len(covered_set):
            errors.append("DUPLICATE_CUE_MAPPING: 存在被多个镜头重复映射的字幕 cue_id")

    if len(shots) >= 20:
        reuse_ratio = reuse_total / len(shots)
        if reuse_ratio > 0.30:
            errors.append(f"IMAGE_REUSE_RATIO_EXCEEDED: reuse 占比 {reuse_ratio:.1%} 超过 30% 硬上限")
        elif reuse_ratio > 0.25:
            warnings.append(f"IMAGE_REUSE_RATIO_HIGH: reuse 占比 {reuse_ratio:.1%} 超过 25% 建议值")

    static_camera_ratio: float | None = None
    if len(shots) >= 20 and camera_behavior_count >= 20:
        static_camera_ratio = round(static_camera_count / camera_behavior_count, 4)
        if static_camera_ratio < 0.30:
            errors.append(
                f"STATIC_CAMERA_RATIO_TOO_LOW: 固定机位（TRIPOD/LOCKED）占比 {static_camera_ratio:.1%} 低于 30% 硬下限（目标 >= 50%）"
            )
        elif static_camera_ratio < 0.45:
            warnings.append(
                f"STATIC_CAMERA_RATIO_LOW: 固定机位（TRIPOD/LOCKED）占比 {static_camera_ratio:.1%} 低于建议值 45%（目标 >= 50%）"
            )
        if consecutive_same_moving_cam > 0:
            warnings.append(
                f"CONSECUTIVE_MOVING_CAMERA: 存在 {consecutive_same_moving_cam} 处连续 3 镜使用相同动态运镜"
            )

    if srt_cues and prev_end_ms is not None:
        srt_end_ms = srt_cues[-1]["end_ms"]
        if abs(prev_end_ms - srt_end_ms) > 1500:
            warnings.append(
                f"END_TIME_DRIFT: 镜头结束时间 {prev_end_ms}ms 与 SRT 结束时间 {srt_end_ms}ms 偏差 {abs(prev_end_ms - srt_end_ms)}ms"
            )

    return {
        "passed": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "stats": {
            "shots_count": len(shots),
            "cues_count": len(cues),
            "srt_cues_count": len(srt_cues),
            "assets_count": len(assets),
            "hero_shots_count": hero_count,
            "reuse_shots_count": reuse_total,
            "static_camera_ratio": static_camera_ratio,
            "timeline_end_ms": prev_end_ms or 0,
        },
    }


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("Usage: validate_stage1.py <stage1_master.json> [source.srt]", file=sys.stderr)
        return 2
    stage1_path = Path(argv[1])
    srt_path = Path(argv[2]) if len(argv) >= 3 else None
    report = validate_stage1_file(stage1_path, srt_path)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
