from __future__ import annotations

import json
from typing import Any

from app.services.storyboard_generator.models import (
    AuthoredShot,
    BatchPlan,
    ShotSkeleton,
    Stage1Master,
    extract_bible_direction,
    extract_bible_guardrails,
    extract_bible_palette,
    extract_bible_theme,
)


def build_system_prompt(master: Stage1Master, *, style_prompt_override: str | None = None) -> str:
    """Episode-level static system prompt designed to maximize DeepSeek prompt-cache hits."""
    bible = master.episode_visual_bible
    theme = extract_bible_theme(bible)
    palette = extract_bible_palette(bible)
    direction = extract_bible_direction(bible)
    guardrails = extract_bible_guardrails(bible)
    categories = bible.get("categories") or {}
    style_prompt = (style_prompt_override or master.project_metadata.get("style_prompt", "")).strip()

    categories_block = ""
    if isinstance(categories, dict) and categories:
        lines = [f"  - {k}: {v}" for k, v in categories.items()]
        categories_block = "Shot Category Legend:\n" + "\n".join(lines) + "\n"

    return (
        "You are a senior documentary director and AI cinematography prompt author for TubeAiFolw.\n"
        "Your task is to author production-ready FLUX 3 Image Klein (`image_prompt`) and LTX 2.5 (`motion_prompt`) "
        "entries for a pre-planned batch of shots from Stage 1.\n\n"
        "=== EPISODE VISUAL BIBLE ===\n"
        f"Central Theme / Arc: {theme or 'Documentary visual storytelling'}\n"
        f"Color & Lighting Palette: {palette or 'Restrained cinematic natural lighting'}\n"
        f"Directing Principles: {direction or 'Preserve historical fidelity, visual restraint, and continuity.'}\n"
        f"{categories_block}"
        f"Global Style Reference (DO NOT paste this verbatim into individual image_prompts): {style_prompt}\n\n"
        "=== MANDATORY GUARDRAILS & SAFETY RULES (ZERO TOLERANCE) ===\n"
        f"{guardrails or 'No graphic violence, gore, nudity, modern text, watermarks, or fabricated legible script.'}\n\n"
        "=== AUTHORING RULES ===\n"
        "1. STRICT LOGICAL CONSISTENCY (CRITICAL):\n"
        "   - If a shot provides `subject`, your `image_prompt` and `visual_description` MUST center on that exact subject.\n"
        "   - Every shot MUST obey `existing_review_note` and ALL rules in MANDATORY GUARDRAILS above "
        "(for example, if guardrails say 'No facial or hand performance', NEVER describe facial expressions or close-up hand acting; "
        "if guardrails say 'Immobile stone', statues/sculptures MUST remain completely motionless).\n"
        "   - If `camera_behavior` is `tripod` or `LOCKED`, the camera MUST remain 100% stationary in `motion_prompt`—NEVER write pan, tilt, track, push in, pull back, dolly, handheld, or drone movement.\n"
        "   - If `motion_archetype` is `DELIBERATE_STILLNESS`, keep BOTH camera and subjects still (only subtle natural light/air ambiance if any).\n"
        "2. ANTI-TEMPLATE BAN:\n"
        "   - Every shot MUST be individually crafted in varied, natural cinematic prose.\n"
        "   - NEVER repeat boilerplate suffixes (e.g. 'Natural directional light, restrained documentary realism, 16:9') "
        "or formulaic motion openers (e.g. 'Begin with...', 'Slowly push toward...', 'Keep the camera locked on...').\n"
        "3. `visual_description` (Simplified Chinese, 1 compact line):\n"
        "   - Format: `【类别】景别与主体动作；具体环境与构图；光影与叙事意图`\n"
        "4. `image_prompt` (English, 55–95 words, STRICTLY 50–105 words; ONLY for `visual_source == 'generate_image'`):\n"
        "   - If `visual_source == 'reuse_shot'`, set `image_prompt` to empty string `\"\"` and `negative_prompt` to `\"\"`.\n"
        "   - Compose for motion affordance (an animatable starting moment for LTX 2.5).\n"
        "   - Include: (a) shot size matching `shot_size`, camera viewpoint, and depth layering; "
        "(b) concrete subject(s) and materials strictly consistent with `referenced_assets` and `subject`; "
        "(c) specific physical setting and tactile materials; "
        "(d) specific time-of-day lighting and color temperature; "
        "(e) every item in `hard_anchors` clearly embodied in the frame.\n"
        "   - Do NOT paste the global `style_prompt` into `image_prompt`.\n"
        "5. `negative_prompt` (English, concise comma-separated exclusions specific to this shot).\n"
        "6. `motion_prompt` (English, 35–60 words, STRICTLY 30–70 words; REQUIRED for EVERY shot):\n"
        "   - Match `motion_archetype` and `camera_behavior` strictly.\n"
        "   - Describe: brief starting-state anchor (without copying `image_prompt`) -> ONE primary continuous motion (or deliberate stillness) "
        "-> exact camera behavior (`tripod`/`LOCKED` = fixed unmoving frame) -> stable end state completable within `duration_ms`.\n"
        "   - For 7,500–10,000 ms shots, favor steady single-beat motion rather than complex multi-step choreography.\n"
        "   - Never introduce unseen characters, subtitles, or off-frame magic.\n"
        "7. `ref_usage_notes` (JSON object mapping each `asset_id` in `ref_assets` -> concise Simplified Chinese usage note):\n"
        "   - For `generate_image` shots, provide a note for EVERY `asset_id` listed in `ref_assets` explaining its role/placement in this shot.\n"
        "   - For `reuse_shot`, return `{}`.\n"
        "8. `review_note` (Simplified Chinese or original language):\n"
        "   - Preserve any `existing_review_note` caveats.\n"
        "   - If `priority == 'HERO_HOOK'`, `review_note` MUST start with `[HERO_HOOK]`.\n\n"
        "=== STRICT JSON OUTPUT FORMAT ===\n"
        "Return ONLY a single valid JSON object with this exact shape:\n"
        "{\n"
        "  \"shots\": [\n"
        "    {\n"
        "      \"shot_id\": \"S000001\",\n"
        "      \"visual_description\": \"【类别】景别，...；...；...。\",\n"
        "      \"image_prompt\": \"55-95 English words...\",\n"
        "      \"negative_prompt\": \"Concise exclusions...\",\n"
        "      \"motion_prompt\": \"35-60 English words...\",\n"
        "      \"ref_usage_notes\": {\"A000001\": \"资产名称 · 在本镜中的角色与位置\"},\n"
        "      \"review_note\": \"[HERO_HOOK] ...\"\n"
        "    }\n"
        "  ]\n"
        "}\n"
        "Include EVERY `shot_id` from the input batch in the exact same order, with no markdown fences or commentary."
    )


def build_batch_user_prompt(
    master: Stage1Master,
    batch: BatchPlan,
    prev_tail: list[tuple[ShotSkeleton, AuthoredShot]] | None = None,
) -> str:
    assets_payload = [asset.to_compact_dict() for asset in batch.referenced_assets(master)]
    shots_payload = [shot.to_prompt_dict() for shot in batch.shots]

    continuity_payload: list[dict[str, str]] = []
    if prev_tail:
        for skeleton, authored in prev_tail[-2:]:
            continuity_payload.append(
                {
                    "shot_id": skeleton.shot_id,
                    "shot_size": skeleton.shot_size,
                    "visual_description": authored.visual_description,
                }
            )

    payload: dict[str, Any] = {
        "batch_id": batch.batch_id,
        "hero_batch": batch.is_hero_batch,
        "mini_sequences": batch.sequence_titles,
        "referenced_assets": assets_payload,
        "previous_batch_tail_for_continuity": continuity_payload,
        "shots_to_author": shots_payload,
    }
    return (
        "Author the complete storyboard prompts for every shot in `shots_to_author` below. "
        "Respect every `subject`, `shot_size`, `motion_archetype`, `camera_behavior`, `hard_anchors`, "
        "`existing_review_note`, and `ref_assets`.\n\n"
        + json.dumps(payload, ensure_ascii=False, indent=2)
    )


def build_repair_user_prompt(
    master: Stage1Master,
    failed_items: list[tuple[ShotSkeleton, AuthoredShot | None, list[str]]],
) -> str:
    by_id = master.assets_by_id
    seen_assets: set[str] = set()
    assets_payload: list[dict[str, str]] = []
    items_payload: list[dict[str, Any]] = []

    for skeleton, current, errors in failed_items:
        for asset_id in skeleton.ref_assets:
            if asset_id not in seen_assets and asset_id in by_id:
                seen_assets.add(asset_id)
                assets_payload.append(by_id[asset_id].to_compact_dict())
        items_payload.append(
            {
                "skeleton": skeleton.to_prompt_dict(),
                "previous_draft": current.to_dict() if current else None,
                "qa_errors_to_fix": errors,
            }
        )

    payload = {
        "task": "REPAIR_FAILED_SHOTS",
        "referenced_assets": assets_payload,
        "failed_shots": items_payload,
    }
    return (
        "The following shots failed automated QA checks. Rewrite ONLY these shots to fix every item in "
        "`qa_errors_to_fix` while maintaining cinematic documentary quality, strict logical consistency, "
        "and word-count bounds (`image_prompt`: 55–95 words, `motion_prompt`: 35–60 words). "
        "Return `{ \"shots\": [...] }`.\n\n"
        + json.dumps(payload, ensure_ascii=False, indent=2)
    )
