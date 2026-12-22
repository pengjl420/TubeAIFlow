from __future__ import annotations

from pathlib import Path

from openpyxl import load_workbook

from app.config import DEFAULT_STORYBOARD_TEMPLATE_PATH
from app.infrastructure.atomic_files import atomic_output_path
from app.services.shot_book_import import parse_shot_book
from app.services.storyboard_generator.models import AssetSpec, AuthoredShot, Stage1Master
from app.services.storyboard_generator.qa import QAIssue


ASSET_TYPE_LABELS = {
    "character": "人物身份与服饰",
    "environment": "空间结构与材质",
    "prop": "器物造型与质地",
}


def assemble_storyboard_workbook(
    *,
    master: Stage1Master,
    authored_by_id: dict[str, AuthoredShot],
    issues: list[QAIssue],
    output_path: Path,
    template_path: Path | None = None,
    project_title: str | None = None,
    srt_path: Path | None = None,
    aspect_ratio: str | None = None,
    style_prompt: str | None = None,
    style_negative_prompt: str | None = None,
) -> Path:
    """Populate the exact 8-sheet TubeAiFolw Excel template and verify via parse_shot_book()."""
    resolved_template = Path(template_path or DEFAULT_STORYBOARD_TEMPLATE_PATH).expanduser().resolve()
    if not resolved_template.is_file():
        raise FileNotFoundError(f"找不到分镜 Excel 模板：{resolved_template}")

    workbook = load_workbook(resolved_template)
    try:
        metadata = master.resolved_project_metadata(
            project_title=project_title,
            srt_path=srt_path,
            aspect_ratio=aspect_ratio,
            style_prompt=style_prompt,
            style_negative_prompt=style_negative_prompt,
        )

        # 1. 项目
        ws_project = workbook["项目"]
        for row_idx in range(2, ws_project.max_row + 1):
            key = str(ws_project.cell(row=row_idx, column=1).value or "").strip()
            if key in metadata:
                ws_project.cell(row=row_idx, column=2, value=metadata[key])

        # 2. 原始字幕
        ws_cues = workbook["原始字幕"]
        _clear_data_rows(ws_cues)
        for idx, cue in enumerate(master.cues, start=2):
            ws_cues.cell(row=idx, column=1, value=cue.cue_id)
            ws_cues.cell(row=idx, column=2, value=cue.cue_order)
            ws_cues.cell(row=idx, column=3, value=cue.source_label)
            ws_cues.cell(row=idx, column=4, value=cue.start_ms)
            ws_cues.cell(row=idx, column=5, value=cue.end_ms)
            _write_text_cell(ws_cues, idx, 6, cue.text_original)

        # 3. 分镜
        ws_shots = workbook["分镜"]
        _clear_data_rows(ws_shots)
        for idx, skeleton in enumerate(master.shots, start=2):
            authored = authored_by_id.get(skeleton.shot_id)
            visual_desc = authored.visual_description if authored else ""
            image_prompt = (
                authored.image_prompt if (authored and skeleton.visual_source == "generate_image") else ""
            )
            negative_prompt = (
                authored.negative_prompt if (authored and skeleton.visual_source == "generate_image") else ""
            )
            motion_prompt = authored.motion_prompt if authored else ""
            review_note = _merge_review_note(skeleton.review_note, authored.review_note if authored else "", skeleton.is_hero_hook)

            ws_shots.cell(row=idx, column=1, value=skeleton.shot_id)
            ws_shots.cell(row=idx, column=2, value=skeleton.shot_order)
            ws_shots.cell(row=idx, column=3, value=skeleton.start_ms)
            ws_shots.cell(row=idx, column=4, value=skeleton.end_ms)
            ws_shots.cell(row=idx, column=5, value=skeleton.duration_ms)
            ws_shots.cell(row=idx, column=6, value=skeleton.visual_source)
            _write_text_cell(ws_shots, idx, 7, visual_desc)
            _write_text_cell(ws_shots, idx, 8, image_prompt)
            _write_text_cell(ws_shots, idx, 9, negative_prompt)
            _write_text_cell(ws_shots, idx, 10, motion_prompt)
            ws_shots.cell(row=idx, column=11, value=skeleton.reuse_shot_id)
            _write_text_cell(ws_shots, idx, 12, review_note)

        # 4. 镜头字幕
        ws_shot_cues = workbook["镜头字幕"]
        _clear_data_rows(ws_shot_cues)
        cue_order_map = {cue.cue_id: cue.cue_order for cue in master.cues}
        shot_cue_pairs: list[tuple[int, str, str]] = []
        seen_shot_cues: set[tuple[str, str]] = set()
        for skeleton in master.shots:
            for cue_id in skeleton.cue_ids:
                pair = (skeleton.shot_id, cue_id)
                if pair in seen_shot_cues:
                    continue
                seen_shot_cues.add(pair)
                shot_cue_pairs.append((cue_order_map.get(cue_id, 0), skeleton.shot_id, cue_id))
        shot_cue_pairs.sort(key=lambda item: item[0])
        for idx, (_, shot_id, cue_id) in enumerate(shot_cue_pairs, start=2):
            ws_shot_cues.cell(row=idx, column=1, value=shot_id)
            ws_shot_cues.cell(row=idx, column=2, value=cue_id)

        # 5. 参考资产
        ws_assets = workbook["参考资产"]
        _clear_data_rows(ws_assets)
        for idx, asset in enumerate(master.assets, start=2):
            ws_assets.cell(row=idx, column=1, value=asset.asset_id)
            ws_assets.cell(row=idx, column=2, value=asset.entity_id)
            ws_assets.cell(row=idx, column=3, value=asset.asset_type)
            ws_assets.cell(row=idx, column=4, value=asset.display_name)
            ws_assets.cell(row=idx, column=5, value=asset.variant_key)
            ws_assets.cell(row=idx, column=6, value=asset.reference_mode)
            ws_assets.cell(row=idx, column=7, value=asset.reference_prompt)
            ws_assets.cell(row=idx, column=8, value=asset.source_note)

        # 6. 镜头参考（仅 generate_image）
        ws_shot_assets = workbook["镜头参考"]
        _clear_data_rows(ws_shot_assets)
        assets_by_id = master.assets_by_id
        ref_row = 2
        for skeleton in master.shots:
            if skeleton.visual_source != "generate_image":
                continue
            authored = authored_by_id.get(skeleton.shot_id)
            notes = authored.ref_usage_notes if authored else {}
            seen: set[str] = set()
            ref_order = 0
            for asset_id in skeleton.ref_assets:
                if asset_id in seen or asset_id not in assets_by_id:
                    continue
                seen.add(asset_id)
                ref_order += 1
                asset = assets_by_id[asset_id]
                usage_note = notes.get(asset_id) or _default_usage_note(asset)
                ws_shot_assets.cell(row=ref_row, column=1, value=skeleton.shot_id)
                ws_shot_assets.cell(row=ref_row, column=2, value=asset_id)
                ws_shot_assets.cell(row=ref_row, column=3, value=ref_order)
                ws_shot_assets.cell(row=ref_row, column=4, value=usage_note)
                ref_row += 1

        # 7. 校验问题
        ws_issues = workbook["校验问题"]
        _clear_data_rows(ws_issues)
        for idx, issue in enumerate(issues, start=2):
            ws_issues.cell(row=idx, column=1, value=issue.severity.lower())
            ws_issues.cell(row=idx, column=2, value=issue.object_id)
            ws_issues.cell(row=idx, column=3, value=issue.code)
            _write_text_cell(ws_issues, idx, 4, issue.detail)

        # 8. 字段字典：原样保留，不做任何修改

        output_path = Path(output_path).expanduser().resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with atomic_output_path(output_path) as temp_path:
            workbook.save(temp_path)
    finally:
        workbook.close()

    # Reopen from disk and validate with TubeAiFolw's real importer
    raw_bytes = output_path.read_bytes()
    try:
        parse_shot_book(raw_bytes, output_path.name)
    except ValueError as exc:
        if any(item.severity == "error" for item in issues):
            issues.append(QAIssue("error", "WORKBOOK", "WORKBOOK_IMPORT_CHECK", str(exc)))
        else:
            raise
    return output_path


def _write_text_cell(worksheet, row: int, column: int, value: str) -> None:
    cell = worksheet.cell(row=row, column=column, value=value)
    if isinstance(value, str) and value.startswith("="):
        cell.data_type = "s"


def _clear_data_rows(worksheet) -> None:
    if worksheet.max_row > 1:
        worksheet.delete_rows(2, worksheet.max_row - 1)


def _default_usage_note(asset: AssetSpec) -> str:
    label = ASSET_TYPE_LABELS.get(asset.asset_type, "视觉参考")
    return f"{asset.display_name} · {label}"


def _merge_review_note(existing: str, authored: str, is_hero: bool) -> str:
    note = authored.strip() or existing.strip()
    if is_hero and not note.startswith("[HERO_HOOK]"):
        note = f"[HERO_HOOK] {note}".strip()
    return note
