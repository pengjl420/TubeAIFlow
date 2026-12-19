import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import Session, func, select

from app.database import begin_immediate, get_session
from app.infrastructure.output_names import new_record_id
from app.models.video_plan import StandardPrompt, StandardPromptCategory
from app.shared.time import utc_now_iso


router = APIRouter(prefix="/standard-prompts", tags=["standard-prompts"])

CATEGORY_BUNDLE_FORMAT = "tubeaiflow-prompt-categories"
CATEGORY_BUNDLE_VERSION = 1
MAX_CATEGORY_NAME_LENGTH = 30
MAX_PROMPT_TITLE_LENGTH = 80
MAX_IMPORT_CATEGORIES = 100
MAX_IMPORT_PROMPTS = 1000
RESERVED_CATEGORY_NAMES = {"全部", "未分类"}


class PromptUpdate(BaseModel):
    content: str = Field(min_length=1)
    title: str | None = Field(default=None, min_length=1, max_length=80)
    category_id: str | None = None
    usage_notes: str | None = None


class PromptCreate(PromptUpdate):
    title: str = Field(min_length=1, max_length=80)


class PromptOrderUpdate(BaseModel):
    category_id: str | None = None
    expected: list[str]
    keys: list[str]


class CategoryInput(BaseModel):
    id: str | None = None
    name: str = Field(min_length=1, max_length=30)


class CategoryUpdate(BaseModel):
    expected: list[CategoryInput]
    categories: list[CategoryInput]


class CategoryExportRequest(BaseModel):
    category_ids: list[str] = Field(min_length=1)


class PromptImportItem(BaseModel):
    title: str = Field(min_length=1, max_length=MAX_PROMPT_TITLE_LENGTH)
    usage_notes: str | None = ""
    content: str = Field(min_length=1)


class CategoryImportItem(BaseModel):
    name: str = Field(min_length=1, max_length=MAX_CATEGORY_NAME_LENGTH)
    prompts: list[PromptImportItem] = Field(default_factory=list)


class CategoryImportRequest(BaseModel):
    format: str
    version: int
    categories: list[CategoryImportItem] = Field(min_length=1, max_length=MAX_IMPORT_CATEGORIES)


def _current_unix_seconds() -> int:
    return int(time.time())


def _resolve_import_category_name(base_name: str, used_names: set[str], timestamp: int) -> str:
    if base_name not in used_names:
        return base_name
    ts = timestamp
    while True:
        suffix = f"_{ts}"
        prefix_limit = MAX_CATEGORY_NAME_LENGTH - len(suffix)
        prefix = base_name[:prefix_limit].rstrip()
        candidate = f"{prefix}{suffix}" if prefix else f"导入{suffix}"
        if candidate not in used_names and candidate not in RESERVED_CATEGORY_NAMES:
            return candidate
        ts += 1


def _ordered_categories(session: Session):
    return session.exec(
        select(StandardPromptCategory).order_by(StandardPromptCategory.position, StandardPromptCategory.id)
    ).all()


@router.get("/categories")
def list_categories(session: Session = Depends(get_session)) -> dict:
    return {"success": True, "data": _ordered_categories(session)}


@router.put("/categories")
def update_categories(payload: CategoryUpdate, session: Session = Depends(get_session)) -> dict:
    begin_immediate(session)
    current = _ordered_categories(session)
    if [(row.id, row.name) for row in current] != [(row.id, row.name) for row in payload.expected]:
        raise HTTPException(status_code=409, detail="分类已在其他窗口更新，请刷新页面后重试")

    existing = {row.id: row for row in current}
    ids = [row.id for row in payload.categories if row.id is not None]
    names = [row.name.strip() for row in payload.categories]
    if len(ids) != len(set(ids)) or not set(ids).issubset(existing):
        raise HTTPException(status_code=400, detail="分类标识无效")
    if any(not name or name == "全部" or name == "未分类" for name in names) or len(names) != len(set(names)):
        raise HTTPException(status_code=400, detail="请输入有效且不重复的分类名称")

    removed = existing.keys() - set(ids)
    if removed:
        removed_prompts = session.exec(
            select(StandardPrompt).where(StandardPrompt.category_id.in_(removed))
        ).all()
        for prompt in removed_prompts:
            session.delete(prompt)
        session.flush()
        for category_id in removed:
            session.delete(existing[category_id])

    saved = []
    for position, (entry, name) in enumerate(zip(payload.categories, names)):
        if entry.id is None:
            row = StandardPromptCategory(id=new_record_id(session, StandardPromptCategory), name=name, position=position)
            session.add(row)
            session.flush()
        else:
            row = existing[entry.id]
            row.name = name
            row.position = position
        saved.append(row.model_dump())
    session.commit()
    return {"success": True, "data": saved}


@router.post("/categories/export")
def export_categories(payload: CategoryExportRequest, session: Session = Depends(get_session)) -> dict:
    requested_ids = list(dict.fromkeys(payload.category_ids))
    ordered = _ordered_categories(session)
    existing_ids = {row.id for row in ordered}
    if any(category_id not in existing_ids for category_id in requested_ids):
        raise HTTPException(status_code=404, detail="所选分类已不存在，请刷新页面后重试")

    selected_set = set(requested_ids)
    selected_categories = [row for row in ordered if row.id in selected_set]
    prompts = session.exec(
        select(StandardPrompt)
        .where(StandardPrompt.category_id.in_(selected_set))
        .order_by(StandardPrompt.position, StandardPrompt.key)
    ).all()
    prompts_by_category: dict[str, list[dict]] = {row.id: [] for row in selected_categories}
    for prompt in prompts:
        if prompt.category_id in prompts_by_category:
            prompts_by_category[prompt.category_id].append(
                {
                    "title": prompt.title,
                    "usage_notes": prompt.usage_notes or "",
                    "content": prompt.content,
                }
            )

    return {
        "success": True,
        "data": {
            "format": CATEGORY_BUNDLE_FORMAT,
            "version": CATEGORY_BUNDLE_VERSION,
            "exported_at": utc_now_iso(),
            "categories": [
                {
                    "name": row.name,
                    "prompts": prompts_by_category[row.id],
                }
                for row in selected_categories
            ],
        },
    }


@router.post("/categories/import", status_code=201)
def import_categories(payload: CategoryImportRequest, session: Session = Depends(get_session)) -> dict:
    if payload.format != CATEGORY_BUNDLE_FORMAT or payload.version != CATEGORY_BUNDLE_VERSION:
        raise HTTPException(status_code=400, detail="导入文件格式不受支持，请选择有效的分类导出文件")

    total_prompts = sum(len(item.prompts) for item in payload.categories)
    if total_prompts > MAX_IMPORT_PROMPTS:
        raise HTTPException(status_code=400, detail=f"单次最多导入 {MAX_IMPORT_PROMPTS} 条提示词")

    normalized_categories: list[tuple[str, list[tuple[str, str, str]]]] = []
    for item in payload.categories:
        name = item.name.strip()
        if not name or name in RESERVED_CATEGORY_NAMES:
            raise HTTPException(status_code=400, detail="导入文件中包含无效的分类名称")
        normalized_prompts: list[tuple[str, str, str]] = []
        for prompt in item.prompts:
            title = prompt.title.strip()
            if not title:
                raise HTTPException(status_code=400, detail="导入文件中包含空白提示词名称")
            if not prompt.content.strip():
                raise HTTPException(status_code=400, detail="导入文件中包含空白提示词内容")
            notes = prompt.usage_notes or ""
            normalized_prompts.append((title, notes if notes.strip() else "", prompt.content))
        normalized_categories.append((name, normalized_prompts))

    begin_immediate(session)
    existing = _ordered_categories(session)
    used_names = {row.name for row in existing}
    next_category_position = max((row.position for row in existing), default=-1) + 1
    last_prompt_position = session.exec(select(func.max(StandardPrompt.position))).one()
    next_prompt_position = 0 if last_prompt_position is None else last_prompt_position + 1

    now_iso = utc_now_iso()
    now_ts = _current_unix_seconds()
    imported_categories: list[dict] = []
    imported_prompts: list[dict] = []
    renamed: list[dict[str, str]] = []

    for base_name, prompts in normalized_categories:
        resolved_name = _resolve_import_category_name(base_name, used_names, now_ts)
        used_names.add(resolved_name)
        if resolved_name != base_name:
            renamed.append({"original": base_name, "resolved": resolved_name})

        category_row = StandardPromptCategory(
            id=new_record_id(session, StandardPromptCategory),
            name=resolved_name,
            position=next_category_position,
        )
        next_category_position += 1
        session.add(category_row)
        session.flush()
        imported_categories.append(category_row.model_dump())

        for title, usage_notes, content in prompts:
            prompt_row = StandardPrompt(
                key=new_record_id(session, StandardPrompt),
                title=title,
                usage_notes=usage_notes,
                content=content,
                updated_at=now_iso,
                category_id=category_row.id,
                position=next_prompt_position,
            )
            next_prompt_position += 1
            session.add(prompt_row)
            session.flush()
            imported_prompts.append(prompt_row.model_dump())

    session.commit()
    return {
        "success": True,
        "data": {
            "categories": imported_categories,
            "prompts": imported_prompts,
            "renamed": renamed,
        },
    }


def _apply_prompt_fields(prompt: StandardPrompt, payload: PromptUpdate, session: Session) -> None:
    if not payload.content.strip():
        raise HTTPException(status_code=400, detail="请输入提示词内容")
    if "title" in payload.model_fields_set:
        if not (payload.title and payload.title.strip()):
            raise HTTPException(status_code=400, detail="请输入提示词名称")
        prompt.title = payload.title.strip()
    if "category_id" in payload.model_fields_set:
        if payload.category_id is not None and session.get(StandardPromptCategory, payload.category_id) is None:
            raise HTTPException(status_code=409, detail="所选分类已不存在，请刷新页面后重试")
        prompt.category_id = payload.category_id
    if "usage_notes" in payload.model_fields_set:
        notes = payload.usage_notes or ""
        prompt.usage_notes = notes if notes.strip() else ""
    prompt.content = payload.content
    prompt.updated_at = utc_now_iso()


@router.get("")
def list_prompts(session: Session = Depends(get_session)) -> dict:
    prompts = session.exec(select(StandardPrompt).order_by(StandardPrompt.position, StandardPrompt.key)).all()
    return {"success": True, "data": prompts}


@router.put("/order")
def update_prompt_order(payload: PromptOrderUpdate, session: Session = Depends(get_session)) -> dict:
    if payload.category_id is None:
        raise HTTPException(status_code=400, detail="请进入具体分类后调整提示词顺序")
    begin_immediate(session)
    all_prompts = session.exec(
        select(StandardPrompt).order_by(StandardPrompt.position, StandardPrompt.key)
    ).all()
    current = [prompt for prompt in all_prompts if prompt.category_id == payload.category_id]
    prompts = {prompt.key: prompt for prompt in current}
    if list(prompts) != payload.expected:
        raise HTTPException(status_code=409, detail="提示词列表已在其他窗口更新，请刷新页面后重试")
    if len(payload.keys) != len(prompts) or set(payload.keys) != prompts.keys():
        raise HTTPException(status_code=400, detail="提示词排序无效")

    positions = [prompt.position for prompt in current]
    for key, position in zip(payload.keys, positions):
        prompts[key].position = position
    saved_positions = [{"key": prompt.key, "position": prompt.position} for prompt in all_prompts]
    session.commit()
    return {"success": True, "data": saved_positions}


@router.post("", status_code=201)
def create_prompt(payload: PromptCreate, session: Session = Depends(get_session)) -> dict:
    begin_immediate(session)
    last_position = session.exec(select(func.max(StandardPrompt.position))).one()
    prompt = StandardPrompt(
        key=new_record_id(session, StandardPrompt),
        title=payload.title,
        content=payload.content,
        position=0 if last_position is None else last_position + 1,
    )
    _apply_prompt_fields(prompt, payload, session)
    session.add(prompt)
    session.commit()
    session.refresh(prompt)
    return {"success": True, "data": prompt}


@router.put("/{key}")
def update_prompt(key: str, payload: PromptUpdate, session: Session = Depends(get_session)) -> dict:
    begin_immediate(session)
    prompt = session.get(StandardPrompt, key)
    if prompt is None:
        raise HTTPException(status_code=404, detail="标准提示词不存在")
    _apply_prompt_fields(prompt, payload, session)
    session.commit()
    session.refresh(prompt)
    return {"success": True, "data": prompt}


@router.delete("/{key}")
def delete_prompt(key: str, session: Session = Depends(get_session)) -> dict:
    begin_immediate(session)
    prompt = session.get(StandardPrompt, key)
    if prompt is None:
        raise HTTPException(status_code=404, detail="标准提示词不存在")
    session.delete(prompt)
    session.commit()
    return {"success": True, "data": {"key": key}}
