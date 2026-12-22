from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from app.services.storyboard_generator.models import (
    AuthoredShot,
    ShotSkeleton,
    Stage1Master,
    extract_bible_guardrails,
)


IMAGE_WORDS_HARD_MIN = 55
IMAGE_WORDS_HARD_MAX = 145
MOTION_WORDS_HARD_MIN = 30
MOTION_WORDS_HARD_MAX = 85

BANNED_MOTION_OPENERS = (
    "begin with ",
    "start with ",
    "slowly push toward ",
    "slowly push in on ",
    "keep the camera locked on ",
    "the camera slowly ",
    "a slow pan ",
    "a gentle lateral ",
)

SETTLE_ENDING_PATTERN = re.compile(
    r"\b(?:then\s+settles?|eases?\s+to\s+a\s+stop|comes?\s+to\s+(?:a\s+)?(?:rest|stop)|"
    r"settling\s+into\s+stillness|holds?\s+the\s+frame\s+still)\b",
    flags=re.IGNORECASE,
)

BANNED_STYLE_SUFFIXES = (
    "natural directional light, restrained documentary realism, 16:9",
    "cinematic biblical documentary realism",
    "dark archival cinema, dramatic rembrandt chiaroscuro",
)

STATIC_CAMERA_BEHAVIORS = {"tripod", "locked", "static", "fixed", "locked_off", "locked-off"}

NEGATED_CAMERA_MOVE_PATTERN = re.compile(
    r"\b(?:no|without(?:\s+any)?|never|zero|avoid(?:ing)?)\s+"
    r"(?:camera\s+)?"
    r"(?:pan(?:s|ning)?|tilt(?:s|ing)?|track(?:s|ing)?|dolly(?:ing)?|push(?:es|ing)?\s+in|"
    r"pull(?:s|ing)?\s+back|handheld|drone|crane|lateral\s+drift|movement|motion)"
    r"(?:\s*(?:,|or|and|/)\s*(?:camera\s+)?"
    r"(?:pan(?:s|ning)?|tilt(?:s|ing)?|track(?:s|ing)?|dolly(?:ing)?|push(?:es|ing)?\s+in|"
    r"pull(?:s|ing)?\s+back|handheld|drone|crane|lateral\s+drift|movement|motion))*",
    flags=re.IGNORECASE,
)

CAMERA_MOVE_PATTERN = re.compile(
    r"(?:"
    r"\b(?:the\s+)?(?:camera|lens|frame|viewpoint)\s+"
    r"(?:slowly\s+|gently\s+|smoothly\s+|gradually\s+|steadily\s+|subtly\s+)?"
    r"(?:pans?|tilts?|tracks?|dollies|pushes|pulls|drifts|cranes|glides|sweeps|orbits|follows)\b"
    r"|\b(?:panning|tilting|dollying|dolly\s+(?:in|out|back|forward|left|right|across|along)|"
    r"tracking\s+shot|lateral\s+track|track\s+laterally|"
    r"(?:slow|gentle|smooth|subtle|steady|lateral|horizontal|vertical)\s+(?:pan|tilt|track|tracking|dolly)|"
    r"(?:pan|tilt|track)\s+(?:left|right|up|down|upward|downward|across|along|slowly|gently|smoothly|steadily|laterally)|"
    r"push(?:es|ing)?\s+in|pull(?:s|ing)?\s+back|"
    r"handheld\s+follow|drone\s+drift|lateral\s+drift|crane\s+(?:up|down))\b"
    r")",
    flags=re.IGNORECASE,
)


def _find_camera_move(motion_prompt: str) -> re.Match[str] | None:
    cleaned = NEGATED_CAMERA_MOVE_PATTERN.sub(" ", motion_prompt or "")
    return CAMERA_MOVE_PATTERN.search(cleaned)

FACIAL_OR_HAND_ACTING_PATTERN = re.compile(
    r"\b(?:lips\s+part|mouth\s+shapes|frown(?:s|ing)?|smil(?:e|es|ing)|tears\s+roll|"
    r"eyebrows?\s+furrow|clench(?:es|ing)?\s+(?:his|her|their)\s+fist|fingers?\s+gestur(?:e|es|ing)|"
    r"facial\s+expression|close-up\s+of\s+(?:his|her|a|the)\s+(?:face|hands?))\b",
    flags=re.IGNORECASE,
)

MOVING_STATUE_PATTERN = re.compile(
    r"\b(?:statue|bust|sculpture|marble\s+figure)\s+(?:turns?|moves?|shifts?|nods?|blinks?|walks?)\b",
    flags=re.IGNORECASE,
)


@dataclass(slots=True)
class QAIssue:
    severity: str  # "error" | "warning"
    object_id: str
    code: str
    detail: str


def count_english_words(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*", text or ""))


def validate_shot(
    skeleton: ShotSkeleton,
    authored: AuthoredShot | None,
    master: Stage1Master,
) -> list[QAIssue]:
    issues: list[QAIssue] = []
    sid = skeleton.shot_id
    if authored is None:
        issues.append(QAIssue("error", sid, "MISSING_SHOT", f"{sid} 缺失生成结果"))
        return issues

    if not authored.visual_description.strip():
        issues.append(QAIssue("error", sid, "MISSING_VISUAL_DESCRIPTION", f"{sid} 缺少 visual_description"))

    if skeleton.visual_source == "generate_image":
        if not authored.image_prompt.strip():
            issues.append(QAIssue("error", sid, "MISSING_IMAGE_PROMPT", f"{sid} 为 generate_image 但 image_prompt 为空"))
        else:
            img_words = count_english_words(authored.image_prompt)
            if img_words < IMAGE_WORDS_HARD_MIN or img_words > IMAGE_WORDS_HARD_MAX:
                issues.append(
                    QAIssue(
                        "error",
                        sid,
                        "IMAGE_PROMPT_WORD_COUNT",
                        f"{sid} image_prompt 词数为 {img_words}，超出硬门禁 {IMAGE_WORDS_HARD_MIN}–{IMAGE_WORDS_HARD_MAX}（目标 75–125）",
                    )
                )
            lower_img = authored.image_prompt.lower()
            for banned in BANNED_STYLE_SUFFIXES:
                if banned in lower_img:
                    issues.append(
                        QAIssue(
                            "error",
                            sid,
                            "STYLE_PROMPT_LEAK",
                            f"{sid} image_prompt 包含禁止粘贴的全局风格套话：{banned}",
                        )
                    )
    elif skeleton.visual_source == "reuse_shot":
        if authored.image_prompt.strip():
            issues.append(
                QAIssue(
                    "error",
                    sid,
                    "REUSE_SHOT_HAS_IMAGE_PROMPT",
                    f"{sid} 为 reuse_shot，image_prompt 必须留空",
                )
            )
    elif skeleton.visual_source == "source_asset":
        if not (authored.review_note.strip() or skeleton.review_note.strip()):
            issues.append(
                QAIssue(
                    "error",
                    sid,
                    "MISSING_SOURCE_ASSET_NOTE",
                    f"{sid} 为 source_asset，必须填写 review_note 说明素材来源",
                )
            )

    if not authored.motion_prompt.strip():
        issues.append(QAIssue("error", sid, "MISSING_MOTION_PROMPT", f"{sid} 缺少 motion_prompt"))
    else:
        mot_words = count_english_words(authored.motion_prompt)
        if mot_words < MOTION_WORDS_HARD_MIN or mot_words > MOTION_WORDS_HARD_MAX:
            issues.append(
                QAIssue(
                    "error",
                    sid,
                    "MOTION_PROMPT_WORD_COUNT",
                    f"{sid} motion_prompt 词数为 {mot_words}，超出硬门禁 {MOTION_WORDS_HARD_MIN}–{MOTION_WORDS_HARD_MAX}（目标 40–65）",
                )
            )
        lower_mot = authored.motion_prompt.strip().lower()
        for opener in BANNED_MOTION_OPENERS:
            if lower_mot.startswith(opener):
                issues.append(
                    QAIssue(
                        "error",
                        sid,
                        "BOILERPLATE_MOTION_OPENER",
                        f"{sid} motion_prompt 使用了禁用的模板化开头：{opener.strip()}",
                    )
                )

        # Logical consistency: static camera_behavior vs camera movement in motion_prompt
        cam_norm = skeleton.camera_behavior.strip().lower()
        if cam_norm in STATIC_CAMERA_BEHAVIORS:
            match = _find_camera_move(authored.motion_prompt)
            if match:
                issues.append(
                    QAIssue(
                        "error",
                        sid,
                        "CAMERA_BEHAVIOR_CONFLICT",
                        f"{sid} 的 camera_behavior 为 {skeleton.camera_behavior}（固定机位），"
                        f"但 motion_prompt 出现了冲突的运镜词「{match.group(0)}」",
                    )
                )

        # Logical consistency: DELIBERATE_STILLNESS vs camera movement
        if skeleton.motion_archetype.strip().upper() == "DELIBERATE_STILLNESS":
            match = _find_camera_move(authored.motion_prompt)
            if match:
                issues.append(
                    QAIssue(
                        "error",
                        sid,
                        "STILLNESS_MOTION_CONFLICT",
                        f"{sid} 为 DELIBERATE_STILLNESS，但 motion_prompt 出现了运镜词「{match.group(0)}」",
                    )
                )

    # Guardrail / safety compliance checks
    guardrails_lower = extract_bible_guardrails(master.episode_visual_bible).lower()
    combined_prompt = f"{authored.image_prompt}\n{authored.motion_prompt}"
    if "no facial or hand performance" in guardrails_lower:
        match = FACIAL_OR_HAND_ACTING_PATTERN.search(combined_prompt)
        if match:
            issues.append(
                QAIssue(
                    "error",
                    sid,
                    "SAFETY_CONFLICT",
                    f"{sid} 违反 safety 红线（No facial or hand performance），包含「{match.group(0)}」",
                )
            )
    if "immobile stone" in guardrails_lower:
        match = MOVING_STATUE_PATTERN.search(combined_prompt)
        if match:
            issues.append(
                QAIssue(
                    "error",
                    sid,
                    "SAFETY_CONFLICT",
                    f"{sid} 违反 safety 红线（Immobile stone），包含「{match.group(0)}」",
                )
            )

    if skeleton.is_hero_hook and not authored.review_note.strip().startswith("[HERO_HOOK]"):
        issues.append(
            QAIssue(
                "error",
                sid,
                "HERO_HOOK_TAG_MISSING",
                f"{sid} 位于黄金前 3 分钟，review_note 必须以 [HERO_HOOK] 开头",
            )
        )

    valid_assets = master.assets_by_id
    for asset_id in authored.ref_usage_notes:
        if asset_id not in valid_assets:
            issues.append(
                QAIssue(
                    "warning",
                    sid,
                    "UNKNOWN_REF_ASSET_NOTE",
                    f"{sid} ref_usage_notes 引用了不存在的资产 {asset_id}",
                )
            )

    return issues


def validate_episode(
    master: Stage1Master,
    authored_by_id: dict[str, AuthoredShot],
    *,
    srt_path: Path | None = None,
) -> list[QAIssue]:
    issues: list[QAIssue] = []
    if not master.has_verified_source_sha256(srt_path):
        issues.append(
            QAIssue(
                "warning",
                "PROJECT",
                "SOURCE_SHA256_SYNTHETIC",
                "未关联原始 .srt 文件且 JSON 中缺少 source_sha256，当前为基于字幕文本生成的兜底哈希；如需精确哈希请关联原始 .srt 文件。",
            )
        )

    image_prompt_seen: dict[str, str] = {}
    motion_prompt_seen: dict[str, str] = {}
    prefix_counter: Counter[str] = Counter()
    suffix_counter: Counter[str] = Counter()
    total_gen_shots = 0

    reuse_counts: Counter[str] = Counter()
    reuse_durations: Counter[str] = Counter()
    reuse_total = 0
    settle_ending_count = 0
    motion_authored_count = 0

    for skeleton in master.shots:
        authored = authored_by_id.get(skeleton.shot_id)
        issues.extend(validate_shot(skeleton, authored, master))

        if skeleton.visual_source == "generate_image":
            total_gen_shots += 1
            reuse_counts[skeleton.shot_id] += 1
            reuse_durations[skeleton.shot_id] += skeleton.duration_ms
            if authored and authored.image_prompt.strip():
                norm_img = _norm_text(authored.image_prompt)
                if norm_img in image_prompt_seen:
                    issues.append(
                        QAIssue(
                            "error",
                            skeleton.shot_id,
                            "DUPLICATE_IMAGE_PROMPT",
                            f"{skeleton.shot_id} 与 {image_prompt_seen[norm_img]} 的 image_prompt 完全重复",
                        )
                    )
                else:
                    image_prompt_seen[norm_img] = skeleton.shot_id
                words = norm_img.split()
                if len(words) >= 8:
                    prefix_counter[" ".join(words[:8])] += 1
                    suffix_counter[" ".join(words[-8:])] += 1
        elif skeleton.visual_source == "reuse_shot":
            reuse_total += 1
            if skeleton.is_hero_hook:
                issues.append(
                    QAIssue(
                        "error",
                        skeleton.shot_id,
                        "HERO_WINDOW_REUSE_FORBIDDEN",
                        f"{skeleton.shot_id} 位于黄金前 3 分钟，不允许使用 reuse_shot",
                    )
                )
            if skeleton.reuse_shot_id:
                reuse_counts[skeleton.reuse_shot_id] += 1
                reuse_durations[skeleton.reuse_shot_id] += skeleton.duration_ms

        if authored and authored.motion_prompt.strip():
            motion_authored_count += 1
            if SETTLE_ENDING_PATTERN.search(authored.motion_prompt[-120:]):
                settle_ending_count += 1
            norm_mot = _norm_text(authored.motion_prompt)
            if norm_mot in motion_prompt_seen:
                issues.append(
                    QAIssue(
                        "warning",
                        skeleton.shot_id,
                        "DUPLICATE_MOTION_PROMPT",
                        f"{skeleton.shot_id} 与 {motion_prompt_seen[norm_mot]} 的 motion_prompt 完全重复",
                    )
                )
            else:
                motion_prompt_seen[norm_mot] = skeleton.shot_id

    for orig_id, count in reuse_counts.items():
        if count > 2:
            issues.append(
                QAIssue("error", orig_id, "IMAGE_REUSE_LIMIT_EXCEEDED", f"{orig_id} 被使用了 {count} 次（上限 2 次）")
            )
    for orig_id, dur in reuse_durations.items():
        if dur > 20_000:
            issues.append(
                QAIssue("error", orig_id, "IMAGE_REUSE_DURATION_EXCEEDED", f"{orig_id} 累计时长 {dur} ms 超过 20,000 ms")
            )

    if len(master.shots) >= 20:
        ratio = reuse_total / len(master.shots)
        if ratio > 0.30:
            issues.append(
                QAIssue("error", "PROJECT", "IMAGE_REUSE_RATIO_EXCEEDED", f"全片 reuse_shot 占比 {ratio:.1%} 超过 30%")
            )
        elif ratio > 0.25:
            issues.append(
                QAIssue("warning", "PROJECT", "IMAGE_REUSE_RATIO_HIGH", f"全片 reuse_shot 占比 {ratio:.1%} 超过 25%")
            )

    if total_gen_shots >= 10:
        for label, counter in (("prefix", prefix_counter), ("suffix", suffix_counter)):
            if counter:
                ngram, count = counter.most_common(1)[0]
                if count / total_gen_shots > 0.15:
                    issues.append(
                        QAIssue(
                            "warning",
                            "PROJECT",
                            "BOILERPLATE_PATTERN_DETECTED",
                            f"超过 15% 的镜头共享相同 8 词 {label}（{count}/{total_gen_shots}）：\"{ngram}\"",
                        )
                    )

    if motion_authored_count >= 10 and settle_ending_count / motion_authored_count > 0.25:
        issues.append(
            QAIssue(
                "warning",
                "PROJECT",
                "REPETITIVE_MOTION_STOP_ENDING",
                f"超过 25% 的镜头以停顿/刹停套话收尾（{settle_ending_count}/{motion_authored_count}），建议保留自然动接动节奏",
            )
        )

    return issues


def _norm_text(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())
