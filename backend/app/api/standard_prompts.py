from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.database import get_session
from app.models.video_plan import StandardPrompt
from app.shared.time import utc_now_iso


router = APIRouter(prefix="/standard-prompts", tags=["standard-prompts"])


class PromptUpdate(BaseModel):
    content: str = Field(min_length=1, max_length=20000)


@router.get("")
def list_prompts(session: Session = Depends(get_session)) -> dict:
    prompts = session.exec(select(StandardPrompt).order_by(StandardPrompt.key)).all()
    return {"success": True, "data": prompts}


@router.put("/{key}")
def update_prompt(key: str, payload: PromptUpdate, session: Session = Depends(get_session)) -> dict:
    prompt = session.get(StandardPrompt, key)
    if prompt is None:
        raise HTTPException(status_code=404, detail="标准提示词不存在")
    if not payload.content.strip():
        raise HTTPException(status_code=400, detail="请输入提示词内容")
    prompt.content = payload.content
    prompt.updated_at = utc_now_iso()
    session.commit()
    session.refresh(prompt)
    return {"success": True, "data": prompt}
