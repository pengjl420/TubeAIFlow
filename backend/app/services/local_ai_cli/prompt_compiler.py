"""Compile channel Stage 1 prompts with TubeAiFolw non-interactive CLI execution overrides."""

from __future__ import annotations

import json
import os
from typing import Any


def _python_cmd() -> str:
    return "python" if os.name == "nt" else "python3"


def compile_stage1_prompt(
    channel_prompt_content: str,
    *,
    channel_name: str,
    project_title: str,
    aspect_ratio: str = "16:9",
    has_style_bible: bool = False,
    srt_rel_path: str = "./inputs/source.srt",
    template_rel_path: str = "./inputs/template.xlsx",
    style_bible_rel_path: str = "./inputs/style_bible.txt",
    output_rel_path: str = "./work/stage1_master.json",
    validator_rel_path: str = "./tools/validate_stage1.py",
) -> str:
    style_bible_line = (
        f"- Channel Style Bible: `{style_bible_rel_path}`\n" if has_style_bible else ""
    )
    override_block = f"""

======================================================================
[TUBEAIFLOW AUTOMATION EXECUTION OVERRIDE — MANDATORY]
======================================================================
You are running inside an automated non-interactive TubeAiFolw local CLI workspace.
Follow all creative, visual, pacing, safety, and hard-gate rules from the channel prompt above,
EXCEPT the following machine-execution overrides take strict precedence:

1. **INPUT FILES (already staged inside this working directory):**
   - Complete SRT subtitle file: `{srt_rel_path}`
   - TubeAiFolw 8-sheet Excel template: `{template_rel_path}`
{style_bible_line}   - Channel: `{channel_name}` | Episode Title: `{project_title}` | Aspect Ratio: `{aspect_ratio}`

2. **SCOPE = STAGE 1 ONLY (DO NOT RUN STAGE 2 OR STAGE 3):**
   - Execute **STAGE 1** immediately and save the final JSON to `{output_rel_path}`.
   - Do **NOT** execute Stage 2 batch authoring or Stage 3 Excel assembly (DeepSeek handles Stage 2/3 next).
   - Do **NOT** stop to ask the user for approval or wait for `Batch 1`.

3. **REQUIRED JSON SCHEMA FOR `{output_rel_path}` (UTF-8 JSON object):**
   - `project`: `{{ "project_title": "...", "source_kind": "srt_file", "source_name": "source.srt", "aspect_ratio": "{aspect_ratio}", "style_prompt": "...", "style_negative_prompt": "..." }}`
   - `episode_visual_bible`: object describing episode theme/burden, lighting_arc, palette, direction, thinkers, guardrails, safety.
   - `cues`: array of ALL verbatim SRT cues:
     `{{ "cue_id": "C000001", "cue_order": 1, "source_label": "1", "start_ms": 0, "end_ms": 3420, "text_original": "..." }}`
   - `assets`: array of reference assets (every item MUST have non-empty strings):
     `{{ "asset_id": "A000001", "entity_id": "E000001", "asset_type": "environment", "display_name": "...", "variant_key": "default", "reference_mode": "generate", "reference_prompt": "...", "source_note": "..." }}`
   - `mini_sequences`: array of sequence blocks (include continuity anchors when supported by the channel prompt):
     `{{ "chapter": 1, "title": "...", "first": 1, "last": 8, "start_ms": 0, "end_ms": 62000, "location_anchor": "...", "time_and_weather": "...", "color_anchor": "...", "visual_progression": "...", "era_mode": "..." }}`
   - `shots`: array of chronological shots covering 100% of cues exactly once, with `5000 <= duration_ms <= 10000`:
     `{{ "shot_id": "S000001", "shot_order": 1, "sequence": 1, "chapter": 1, "start_ms": 0, "end_ms": 6200, "duration_ms": 6200, "cue_ids": ["C000001", "C000002"], "visual_source": "generate_image", "reuse_shot_id": "", "category": "...", "subject": "...", "motion_archetype": "ENVIRONMENTAL_MOTION", "camera_behavior": "TRIPOD", "shot_size": "WS", "cut_transition": "ESTABLISH", "scene_layers": {{ "foreground": "...", "midground": "...", "background": "..." }}, "secondary_motion": "...", "priority": "HERO_HOOK", "ref_assets": ["A000001"], "hard_anchors": [], "review_note": "[HERO_HOOK] ..." }}`
   - `audit`: summary audit object.

4. **MANDATORY SELF-VALIDATION BEFORE EXITING:**
   After writing `{output_rel_path}`, you MUST run:
   ```bash
   {_python_cmd()} {validator_rel_path} {output_rel_path} {srt_rel_path}
   ```
   If validation reports any errors (`"passed": false`), fix `{output_rel_path}` and re-run the validator until `"passed": true` (exit code 0), then finish concisely.
"""
    return f"{channel_prompt_content.rstrip()}\n{override_block.strip()}\n"


def compile_stage1_repair_prompt(
    validation_report: dict[str, Any],
    *,
    output_rel_path: str = "./work/stage1_master.json",
    srt_rel_path: str = "./inputs/source.srt",
    validator_rel_path: str = "./tools/validate_stage1.py",
) -> str:
    errors = validation_report.get("errors") or []
    warnings = validation_report.get("warnings") or []
    return (
        "TubeAiFolw backend validation of `./work/stage1_master.json` FAILED.\n\n"
        "Please fix ALL errors below in-place inside `./work/stage1_master.json` (do NOT run Stage 2/3):\n"
        f"```json\n{json.dumps({'errors': errors, 'warnings': warnings[:10]}, ensure_ascii=False, indent=2)}\n```\n\n"
        f"After fixing, run `{_python_cmd()} {validator_rel_path} {output_rel_path} {srt_rel_path}` "
        "and confirm `passed: true` (exit code 0) before exiting.\n"
    )
