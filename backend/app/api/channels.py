from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlmodel import Session

from app.database import get_session
from app.models.channel import (
    CHANNEL_CLI_PROVIDERS,
    CHANNEL_OUTPUT_CONTRACTS,
    CHANNEL_PROMPT_ROLE_LABELS,
    CHANNEL_PROMPT_ROLES,
    CHANNEL_TOPIC_STATUSES,
)
from app.services import channel_service as service


router = APIRouter(prefix="/channels", tags=["channels"])


class ChannelCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    code: str | None = Field(default=None, max_length=60)
    display_title: str = Field(default="", max_length=120)
    description: str = Field(default="", max_length=500)
    language: str = Field(default="en", max_length=20)
    aspect_ratio: str = Field(default="16:9", max_length=20)
    voice_profile_id: str | None = None
    cli_provider: str = "codex"
    auto_trigger_stage1: bool = False
    auto_continue_deepseek: bool = False
    storyboard_defaults: dict[str, Any] | None = None


class ChannelUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    code: str | None = Field(default=None, max_length=60)
    display_title: str | None = Field(default=None, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    language: str | None = Field(default=None, max_length=20)
    aspect_ratio: str | None = Field(default=None, max_length=20)
    voice_profile_id: str | None = None
    cli_provider: str | None = None
    auto_trigger_stage1: bool | None = None
    auto_continue_deepseek: bool | None = None
    storyboard_defaults: dict[str, Any] | None = None


class ChannelPromptCreateRequest(BaseModel):
    role: str = "custom"
    title: str = Field(min_length=1, max_length=100)
    content: str = Field(min_length=1)
    usage_notes: str = ""
    required_inputs: list[str] = Field(default_factory=list)
    output_contract: str = "custom"
    is_enabled: bool = True


class ChannelPromptUpdateRequest(BaseModel):
    role: str | None = None
    title: str | None = Field(default=None, min_length=1, max_length=100)
    content: str | None = Field(default=None, min_length=1)
    usage_notes: str | None = None
    required_inputs: list[str] | None = None
    output_contract: str | None = None
    is_enabled: bool | None = None
    position: int | None = None


class ChannelTopicCreateRequest(BaseModel):
    episode_code: str = Field(default="", max_length=40)
    title: str = Field(min_length=1, max_length=200)
    target_keyword: str = Field(default="", max_length=200)
    core_angle: str = Field(default="", max_length=1000)
    rationale: str = Field(default="", max_length=2000)
    outline_text: str = ""
    status: str = "planned"


class ChannelTopicUpdateRequest(BaseModel):
    episode_code: str | None = Field(default=None, max_length=40)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    target_keyword: str | None = Field(default=None, max_length=200)
    core_angle: str | None = Field(default=None, max_length=1000)
    rationale: str | None = Field(default=None, max_length=2000)
    outline_text: str | None = None
    status: str | None = None
    voice_task_id: str | None = None


class ChannelBundleImportRequest(BaseModel):
    bundle: dict[str, Any]
    target_channel_id: str | None = None
    replace_prompts: bool = False


@router.get("/meta")
def get_channel_meta() -> dict:
    return {
        "success": True,
        "data": {
            "prompt_roles": [
                {"value": role, "label": CHANNEL_PROMPT_ROLE_LABELS.get(role, role)}
                for role in CHANNEL_PROMPT_ROLES
            ],
            "output_contracts": list(CHANNEL_OUTPUT_CONTRACTS),
            "topic_statuses": list(CHANNEL_TOPIC_STATUSES),
            "cli_providers": list(CHANNEL_CLI_PROVIDERS),
        },
    }


@router.get("")
def list_channels(session: Session = Depends(get_session)) -> dict:
    return {"success": True, "data": service.list_channels(session)}


@router.post("", status_code=201)
def create_channel(payload: ChannelCreateRequest, session: Session = Depends(get_session)) -> dict:
    channel = service.create_channel(
        session,
        name=payload.name,
        code=payload.code,
        display_title=payload.display_title,
        description=payload.description,
        language=payload.language,
        aspect_ratio=payload.aspect_ratio,
        voice_profile_id=payload.voice_profile_id,
        cli_provider=payload.cli_provider,
        auto_trigger_stage1=payload.auto_trigger_stage1,
        auto_continue_deepseek=payload.auto_continue_deepseek,
        storyboard_defaults=payload.storyboard_defaults,
    )
    return {"success": True, "data": service.serialize_channel(session, channel)}


@router.post("/import-preview")
def preview_channel_import(payload: dict[str, Any]) -> dict:
    raw = payload.get("bundle") if isinstance(payload.get("bundle"), dict) else payload
    return {"success": True, "data": service.normalize_import_bundle(raw)}


@router.post("/import", status_code=201)
def import_channel_bundle(
    payload: ChannelBundleImportRequest,
    session: Session = Depends(get_session),
) -> dict:
    result = service.import_channel_bundle(
        session,
        payload.bundle,
        target_channel_id=payload.target_channel_id,
        replace_prompts=payload.replace_prompts,
    )
    return {"success": True, "data": result}


@router.get("/{channel_id}")
def get_channel(channel_id: str, session: Session = Depends(get_session)) -> dict:
    channel = service.get_channel_or_404(session, channel_id)
    return {"success": True, "data": service.serialize_channel(session, channel)}


@router.put("/{channel_id}")
def update_channel(
    channel_id: str,
    payload: ChannelUpdateRequest,
    session: Session = Depends(get_session),
) -> dict:
    updates = payload.model_dump(exclude_unset=True)
    channel = service.update_channel(session, channel_id, updates)
    return {"success": True, "data": service.serialize_channel(session, channel)}


@router.delete("/{channel_id}")
def delete_channel(channel_id: str, session: Session = Depends(get_session)) -> dict:
    service.delete_channel(session, channel_id)
    return {"success": True, "data": {"deleted": channel_id}}


@router.get("/{channel_id}/export")
def export_channel(channel_id: str, session: Session = Depends(get_session)) -> dict:
    return {"success": True, "data": service.export_channel_bundle(session, channel_id)}


@router.post("/{channel_id}/assets/{kind}")
def upload_channel_asset(
    channel_id: str,
    kind: str,
    file: UploadFile = File(...),
    session: Session = Depends(get_session),
) -> dict:
    raw_name = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    data = file.file.read(service.MAX_ASSET_BYTES + 1)
    channel = service.save_channel_asset(session, channel_id, kind, raw_name, data)
    return {"success": True, "data": service.serialize_channel(session, channel)}


@router.get("/{channel_id}/assets/{kind}")
def download_channel_asset(
    channel_id: str,
    kind: str,
    preview: bool = Query(default=False),
    session: Session = Depends(get_session),
):
    channel = service.get_channel_or_404(session, channel_id)
    path = service.channel_asset_path(channel, kind)
    if path is None or not path.is_file():
        raise HTTPException(404, "该频道尚未上传此资产文件")
    if preview and path.suffix.lower() in {".txt", ".md", ".json", ".csv"}:
        size_bytes = path.stat().st_size
        max_preview_bytes = 800_000
        with path.open("rb") as fh:
            raw_chunk = fh.read(max_preview_bytes + 1)
        truncated_by_bytes = len(raw_chunk) > max_preview_bytes
        text = raw_chunk[:max_preview_bytes].decode("utf-8", errors="replace")
        return {
            "success": True,
            "data": {
                "filename": path.name,
                "size_bytes": size_bytes,
                "content": text[:200_000],
                "truncated": truncated_by_bytes or len(text) > 200_000,
            },
        }
    return FileResponse(
        path=path,
        filename=path.name,
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.delete("/{channel_id}/assets/{kind}")
def remove_channel_asset(
    channel_id: str,
    kind: str,
    session: Session = Depends(get_session),
) -> dict:
    channel = service.delete_channel_asset(session, channel_id, kind)
    return {"success": True, "data": service.serialize_channel(session, channel)}


@router.get("/{channel_id}/prompts")
def list_prompts(channel_id: str, session: Session = Depends(get_session)) -> dict:
    return {"success": True, "data": service.list_channel_prompts(session, channel_id)}


@router.post("/{channel_id}/prompts", status_code=201)
def create_prompt(
    channel_id: str,
    payload: ChannelPromptCreateRequest,
    session: Session = Depends(get_session),
) -> dict:
    prompt = service.create_channel_prompt(
        session,
        channel_id,
        role=payload.role,
        title=payload.title,
        content=payload.content,
        usage_notes=payload.usage_notes,
        required_inputs=payload.required_inputs,
        output_contract=payload.output_contract,
        is_enabled=payload.is_enabled,
    )
    return {"success": True, "data": service.serialize_prompt(prompt)}


@router.put("/{channel_id}/prompts/{prompt_id}")
def update_prompt(
    channel_id: str,
    prompt_id: str,
    payload: ChannelPromptUpdateRequest,
    session: Session = Depends(get_session),
) -> dict:
    prompt = service.update_channel_prompt(
        session,
        channel_id,
        prompt_id,
        payload.model_dump(exclude_unset=True),
    )
    return {"success": True, "data": service.serialize_prompt(prompt)}


@router.delete("/{channel_id}/prompts/{prompt_id}")
def delete_prompt(
    channel_id: str,
    prompt_id: str,
    session: Session = Depends(get_session),
) -> dict:
    service.delete_channel_prompt(session, channel_id, prompt_id)
    return {"success": True, "data": {"deleted": prompt_id}}


@router.get("/{channel_id}/topics")
def list_topics(channel_id: str, session: Session = Depends(get_session)) -> dict:
    return {"success": True, "data": service.list_channel_topics(session, channel_id)}


@router.post("/{channel_id}/topics", status_code=201)
def create_topic(
    channel_id: str,
    payload: ChannelTopicCreateRequest,
    session: Session = Depends(get_session),
) -> dict:
    topic = service.create_channel_topic(
        session,
        channel_id,
        episode_code=payload.episode_code,
        title=payload.title,
        target_keyword=payload.target_keyword,
        core_angle=payload.core_angle,
        rationale=payload.rationale,
        outline_text=payload.outline_text,
        status=payload.status,
    )
    return {"success": True, "data": service.serialize_topic(topic)}


@router.put("/{channel_id}/topics/{topic_id}")
def update_topic(
    channel_id: str,
    topic_id: str,
    payload: ChannelTopicUpdateRequest,
    session: Session = Depends(get_session),
) -> dict:
    topic = service.update_channel_topic(
        session,
        channel_id,
        topic_id,
        payload.model_dump(exclude_unset=True),
    )
    return {"success": True, "data": service.serialize_topic(topic)}


@router.delete("/{channel_id}/topics/{topic_id}")
def delete_topic(
    channel_id: str,
    topic_id: str,
    session: Session = Depends(get_session),
) -> dict:
    service.delete_channel_topic(session, channel_id, topic_id)
    return {"success": True, "data": {"deleted": topic_id}}
