import re
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

from openpyxl import load_workbook

from app.models.shot_book import (
    BookAsset, BookCue, BookIssue, BookShot, BookShotAsset, BookShotCue, ShotBook,
)


MAX_FILE_SIZE = 10 * 1024 * 1024
SHEETS = (
    ("分镜", BookShot),
    ("原始字幕", BookCue),
    ("参考资产", BookAsset),
    ("镜头字幕", BookShotCue),
    ("镜头参考", BookShotAsset),
)
METADATA = {
    "schema_version", "project_title", "source_kind", "source_name", "source_sha256",
    "aspect_ratio", "style_prompt", "style_negative_prompt",
}


def _rows(workbook, sheet, fields):
    if sheet not in workbook.sheetnames:
        raise ValueError(f"缺少工作表「{sheet}」")
    worksheet = workbook[sheet]
    worksheet.reset_dimensions()
    rows = worksheet.iter_rows(max_col=64)
    headers = [str(cell.value or "").strip() for cell in next(rows, ())]
    if any(headers.count(name) != 1 for name in fields):
        raise ValueError(f"「{sheet}」缺列或表头重复，应包含 {', '.join(fields)}")
    positions = {name: headers.index(name) for name in fields}
    for number, cells in enumerate(rows, 2):
        if number > 50001:
            raise ValueError(f"「{sheet}」最多支持 50,000 行")
        values = {name: cells[index] for name, index in positions.items()}
        if all(cell.value is None for cell in values.values()):
            continue
        if any(cell.data_type in {"f", "e"} for cell in values.values()):
            raise ValueError(f"「{sheet}」第 {number} 行须使用普通值")
        yield number, {name: cell.value for name, cell in values.items()}


def _table(workbook, sheet, model, book_id):
    fields = {key: field for key, field in model.model_fields.items() if key not in {"book_id", "issue_order"}}
    if model is BookShotAsset:
        # Required/optional is set in the app. The v1 workbook headers stay compatible.
        fields.pop("required")
    result = []
    seen = set()
    for number, values in _rows(workbook, sheet, fields):
        try:
            for key, field in fields.items():
                value = values[key]
                if field.annotation is int:
                    number_value = int(value)
                    if isinstance(value, bool) or (not isinstance(value, str) and value != number_value):
                        raise ValueError(key)
                    if not 0 <= number_value <= 2**31 - 1:
                        raise ValueError(key)
                    values[key] = number_value
                else:
                    values[key] = "" if value is None else str(value).replace("\r\n", "\n").replace("\r", "\n")
                    if field.is_required() and not values[key].strip():
                        raise ValueError(key)
        except (ValueError, TypeError, OverflowError) as exc:
            raise ValueError(f"「{sheet}」第 {number} 行字段无效") from exc
        key = tuple(values[column.name] for column in model.__table__.primary_key if column.name != "book_id")
        if key in seen:
            raise ValueError(f"「{sheet}」第 {number} 行主键重复")
        seen.add(key)
        result.append({"book_id": book_id, **values})
    return result


MAX_SHOT_DURATION_MS = 15_000


def _validate(tables):
    shots = {shot["shot_id"]: shot for shot in tables[BookShot]}
    cues = {cue["cue_id"]: cue for cue in tables[BookCue]}
    assets = {asset["asset_id"]: asset for asset in tables[BookAsset]}
    if not shots or not cues:
        raise ValueError("分镜和原始字幕都必须包含数据")
    for group, order in ((shots, "shot_order"), (cues, "cue_order")):
        if sorted(row[order] for row in group.values()) != list(range(1, len(group) + 1)):
            raise ValueError(f"{order} 必须从 1 连续编号")
        for row_id, row in group.items():
            if row["end_ms"] <= row["start_ms"]:
                raise ValueError(f"{row_id} 的起止时间无效")
            if row["end_ms"] - row["start_ms"] > MAX_SHOT_DURATION_MS:
                raise ValueError(f"{row_id} 的时长超过 {MAX_SHOT_DURATION_MS:,} ms")
    for shot_id, shot in shots.items():
        source = shot["visual_source"]
        if shot["duration_ms"] != shot["end_ms"] - shot["start_ms"]:
            raise ValueError(f"{shot_id} 的持续时间与起止时间不一致")
        if source == "reuse_shot":
            target = shots.get(shot["reuse_shot_id"])
            if not target or target["shot_order"] >= shot["shot_order"] or target["visual_source"] == source:
                raise ValueError(f"{shot_id} 必须复用更早的非复用镜头")
        elif source == "generate_image" and shot["image_prompt"].strip():
            continue
        elif source == "source_asset" and shot["review_note"].strip():
            continue
        else:
            raise ValueError(f"{shot_id} 的视觉来源、图片提示词或审核备注无效")
    links = tables[BookShotCue]
    if {row["cue_id"] for row in links} != set(cues) or {row["shot_id"] for row in links} != set(shots):
        raise ValueError("每条原始字幕必须关联一个有效镜头，且每个镜头必须关联字幕")
    for row in tables[BookShotAsset]:
        shot = shots.get(row["shot_id"])
        if not shot or shot["visual_source"] != "generate_image" or row["asset_id"] not in assets:
            raise ValueError(f"{row['shot_id']} 的参考资产关联无效")
    # Older workbooks can report shorter limits. The original timestamps were checked above.
    tables[BookIssue] = [
        row for row in tables[BookIssue]
        if not (row["code"] in {"SOURCE_CUE_OVER_10S", "SOURCE_CUE_OVER_12S"} and row["object_id"] in cues)
        and not (row["code"] == "SHOT_OVER_10S_SOURCE_PINCH" and row["object_id"] in shots)
        and not (
            row["code"] == "UNSPLITTABLE_CUE"
            and (row["object_id"] in shots or row["object_id"] in cues)
            and re.search(r">\s*(?:10|12),?000\s*ms\b", row["detail"] or "", re.IGNORECASE)
        )
    ]


def _issue_rows(workbook, book_id):
    sheet = "校验问题"
    if sheet not in workbook.sheetnames:
        return []
    worksheet = workbook[sheet]
    worksheet.reset_dimensions()
    rows = worksheet.iter_rows(max_col=64)
    headers = [str(cell.value or "").strip() for cell in next(rows, ())]
    fields = ("severity", "object_id", "code", "detail")
    if any(headers.count(field) != 1 for field in fields):
        return []
    positions = [headers.index(field) for field in fields]
    result = []
    for number, cells in enumerate(rows, 2):
        if number > 50001:
            break
        selected = [cells[index] for index in positions]
        if any(cell.data_type in {"f", "e"} or cell.value is None for cell in selected):
            continue
        values = [str(cell.value).strip() for cell in selected]
        if all(values):
            result.append({"book_id": book_id, "issue_order": number, **dict(zip(fields, values))})
    return result


def parse_shot_book(data: bytes, filename: str):
    if not filename.lower().endswith(".xlsx") or len(data) > MAX_FILE_SIZE:
        raise ValueError("请选择 10 MB 以内的 .xlsx 工作簿")
    try:
        with ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > 250 or sum(item.file_size for item in entries) > 60 * 1024 * 1024:
                raise ValueError("工作簿解压后超出大小限制")
        workbook = load_workbook(BytesIO(data), read_only=True, keep_links=False)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("无法读取 .xlsx 工作簿") from exc
    book_id = sha256(data).hexdigest()
    try:
        metadata = {}
        for _, row in _rows(workbook, "项目", ("key", "value")):
            key = str(row["key"] or "").strip()
            if key in metadata:
                raise ValueError(f"项目字段重复：{key}")
            metadata[key] = "" if row["value"] is None else str(row["value"])
        if not METADATA <= metadata.keys() or metadata["schema_version"] != "tubeaifolw.storyboard.v1":
            raise ValueError("项目字段不完整或版本不是 tubeaifolw.storyboard.v1")
        if not metadata["project_title"].strip():
            raise ValueError("项目标题不能为空")
        book = ShotBook(
            id=book_id, workbook_name=filename, **{key: metadata[key] for key in METADATA}
        )
        tables = {model: _table(workbook, sheet, model, book_id) for sheet, model in SHEETS}
        tables[BookIssue] = _issue_rows(workbook, book_id)
        _validate(tables)
        return book, tables
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("工作簿内容无法解析") from exc
    finally:
        workbook.close()
