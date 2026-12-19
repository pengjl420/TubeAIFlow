from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import Session, func, select

from app.database import begin_immediate, get_session
from app.infrastructure.output_names import new_record_id
from app.models.video_plan import StandardPrompt, StandardPromptCategory
from app.shared.time import utc_now_iso


router = APIRouter(prefix="/standard-prompts", tags=["standard-prompts"])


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
    if removed and session.exec(select(StandardPrompt.key).where(StandardPrompt.category_id.in_(removed)).limit(1)).first():
        raise HTTPException(status_code=409, detail="请先移走待删除分类下的提示词")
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
