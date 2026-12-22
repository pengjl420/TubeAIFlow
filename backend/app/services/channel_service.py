"""Channel management service: profiles, assets, structured prompts, topics, and v1/v2 bundle I/O."""

from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func
from sqlmodel import Session, select

from app.config import DEFAULT_STORYBOARD_TEMPLATE_PATH, get_settings
from app.database import begin_immediate
from app.infrastructure.atomic_files import write_bytes_atomic
from app.infrastructure.file_storage import ensure_inside_workspace
from app.infrastructure.output_names import new_record_id, safe_file_stem
from app.models.channel import (
    CHANNEL_CLI_PROVIDERS,
    CHANNEL_OUTPUT_CONTRACTS,
    CHANNEL_PROMPT_ROLES,
    CHANNEL_TOPIC_STATUSES,
    Channel,
    ChannelPrompt,
    ChannelTopic,
)
from app.models.narration import VoiceProfile
from app.models.voice_generation import VoiceGenerationTask
from app.shared.time import utc_now_iso


CHANNEL_BUNDLE_FORMAT = "tubeaiflow-channel-bundle"
CHANNEL_BUNDLE_VERSION = 2
LEGACY_CATEGORY_BUNDLE_FORMAT = "tubeaiflow-prompt-categories"
LEGACY_CATEGORY_BUNDLE_VERSION = 1

MAX_ASSET_BYTES = 20 * 1024 * 1024
ALLOWED_ASSET_EXTENSIONS: dict[str, set[str]] = {
    "style_bible": {".txt", ".md", ".json"},
    "template_xlsx": {".xlsx"},
    "topic_file": {".xlsx", ".csv", ".md", ".txt", ".json"},
}
ASSET_SUBDIRS: dict[str, str] = {
    "style_bible": "style_bible",
    "template_xlsx": "templates",
    "topic_file": "topics",
}

DEFAULT_STORYBOARD_DEFAULTS: dict[str, Any] = {
    "routing_mode": "hybrid",
    "batch_size": 15,
    "concurrency": 3,
    "max_repair_rounds": 2,
    "execution_mode": "immediate",
    "auto_import": True,
}


def channels_root_dir(workspace: Path | None = None) -> Path:
    base = (workspace or get_settings().workspace_dir).expanduser().resolve()
    root = base / "channels"
    root.mkdir(parents=True, exist_ok=True)
    return root


def channel_dir(channel_id: str, workspace: Path | None = None) -> Path:
    safe_id = "".join(ch for ch in channel_id if ch.isalnum() or ch in {"_", "-"})
    if not safe_id or safe_id != channel_id:
        raise HTTPException(400, "频道标识无效")
    base = (workspace or get_settings().workspace_dir).expanduser().resolve()
    target = channels_root_dir(base) / safe_id
    return ensure_inside_workspace(target, base)


def channel_asset_path(channel: Channel, kind: str, workspace: Path | None = None) -> Path | None:
    if kind not in ASSET_SUBDIRS:
        raise HTTPException(400, f"不支持的频道资产类型：{kind}")
    filename = {
        "style_bible": channel.style_bible_filename,
        "template_xlsx": channel.template_xlsx_filename,
        "topic_file": channel.topic_file_filename,
    }[kind].strip()
    if not filename:
        return None
    base = (workspace or get_settings().workspace_dir).expanduser().resolve()
    candidate = channel_dir(channel.id, base) / ASSET_SUBDIRS[kind] / filename
    try:
        resolved = ensure_inside_workspace(candidate, base)
    except ValueError:
        return None
    return resolved if resolved.is_file() else None


def resolve_channel_template_path(channel: Channel | None, workspace: Path | None = None) -> Path:
    if channel is not None:
        custom = channel_asset_path(channel, "template_xlsx", workspace)
        if custom is not None and custom.is_file():
            return custom
    return DEFAULT_STORYBOARD_TEMPLATE_PATH


def slugify_channel_code(name: str, fallback: str = "channel") -> str:
    ascii_only = re.sub(r"[^a-zA-Z0-9_-]+", "-", name.strip().lower()).strip("-_")
    if ascii_only:
        return ascii_only[:48]
    return fallback


def _resolve_unique_code(session: Session, raw_code: str, *, exclude_id: str | None = None) -> str:
    base = slugify_channel_code(raw_code, fallback=f"ch-{int(time.time())}")
    existing = {
        row.code
        for row in session.exec(select(Channel)).all()
        if exclude_id is None or row.id != exclude_id
    }
    if base not in existing:
        return base
    idx = 2
    while True:
        candidate = f"{base[:42]}-{idx}"
        if candidate not in existing:
            return candidate
        idx += 1


def _resolve_unique_name(session: Session, raw_name: str, *, exclude_id: str | None = None) -> str:
    base = raw_name.strip()[:60]
    existing = {
        row.name
        for row in session.exec(select(Channel)).all()
        if exclude_id is None or row.id != exclude_id
    }
    if base not in existing:
        return base
    ts = int(time.time())
    while True:
        suffix = f"_{ts}"
        candidate = f"{base[: 60 - len(suffix)].rstrip()}{suffix}"
        if candidate not in existing:
            return candidate
        ts += 1


def parse_storyboard_defaults(raw_json: str | None) -> dict[str, Any]:
    defaults = dict(DEFAULT_STORYBOARD_DEFAULTS)
    if not raw_json:
        return defaults
    try:
        parsed = json.loads(raw_json)
    except json.JSONDecodeError:
        return defaults
    if not isinstance(parsed, dict):
        return defaults
    if parsed.get("routing_mode") in {"hybrid", "all_pro", "all_flash"}:
        defaults["routing_mode"] = parsed["routing_mode"]
    if isinstance(parsed.get("batch_size"), int) and 1 <= parsed["batch_size"] <= 30:
        defaults["batch_size"] = parsed["batch_size"]
    if isinstance(parsed.get("concurrency"), int) and 1 <= parsed["concurrency"] <= 8:
        defaults["concurrency"] = parsed["concurrency"]
    if isinstance(parsed.get("max_repair_rounds"), int) and 0 <= parsed["max_repair_rounds"] <= 5:
        defaults["max_repair_rounds"] = parsed["max_repair_rounds"]
    raw_exec_mode = parsed.get("execution_mode")
    if raw_exec_mode in {"immediate", "off_peak"}:
        defaults["execution_mode"] = raw_exec_mode
    elif raw_exec_mode == "off_peak_auto":
        defaults["execution_mode"] = "off_peak"
    if isinstance(parsed.get("auto_import"), bool):
        defaults["auto_import"] = parsed["auto_import"]
    return defaults


def infer_prompt_role_and_meta(
    title: str,
    usage_notes: str = "",
    content: str = "",
) -> tuple[str, list[str], str]:
    """Infer standardized (role, required_inputs, output_contract) from legacy v1 prompt metadata."""
    haystack = f"{title} {usage_notes}".lower()
    content_head = content[:1500].lower()

    if any(k in haystack for k in ("分镜", "storyboard", "shot skeleton")) or "stage1_master.json" in content_head:
        return ("storyboard_stage1", ["srt_file", "xlsx_template"], "stage1_master_json")
    if any(k in haystack for k in ("大纲", "outline")):
        return ("outline_plan", ["style_bible", "episode_brief"], "markdown")
    if any(k in haystack for k in ("1-3", "1至3", "chapters 1, 2, and 3")):
        return ("script_batch_1_3", ["style_bible"], "plain_text")
    if any(k in haystack for k in ("4-6", "4至6", "chapters 4, 5, and 6")):
        return ("script_batch_4_6", [], "plain_text")
    if any(k in haystack for k in ("7-9", "7至9", "chapters 7, 8, and 9")):
        return ("script_batch_7_9", [], "plain_text")
    if any(k in haystack for k in ("口语化", "断句", "spoken", "tts")):
        return ("spoken_polish", ["script_txt"], "plain_text")
    if any(k in haystack for k in ("发布套件", "publishing package", "youtube publishing")):
        return ("publish_kit", ["style_bible", "srt_file"], "markdown")
    if any(k in haystack for k in ("封面", "thumbnail")):
        return ("thumbnail_gen", ["thumbnail_concept"], "image")
    return ("custom", [], "custom")


def get_channel_or_404(session: Session, channel_id: str) -> Channel:
    channel = session.get(Channel, channel_id)
    if channel is None:
        raise HTTPException(404, "频道不存在")
    return channel


def _validate_voice_profile_exists(session: Session, voice_profile_id: str | None) -> str | None:
    clean = (voice_profile_id or "").strip() or None
    if clean is None:
        return None
    if session.get(VoiceProfile, clean) is None:
        raise HTTPException(400, "所选音色不存在，请刷新后重试")
    return clean


def serialize_prompt(prompt: ChannelPrompt) -> dict[str, Any]:
    try:
        required_inputs = json.loads(prompt.required_inputs_json or "[]")
        if not isinstance(required_inputs, list):
            required_inputs = []
    except json.JSONDecodeError:
        required_inputs = []
    return {
        "id": prompt.id,
        "channel_id": prompt.channel_id,
        "role": prompt.role,
        "title": prompt.title,
        "usage_notes": prompt.usage_notes,
        "content": prompt.content,
        "required_inputs": [str(item) for item in required_inputs],
        "output_contract": prompt.output_contract,
        "is_enabled": bool(prompt.is_enabled),
        "position": prompt.position,
        "updated_at": prompt.updated_at,
    }


def serialize_topic(topic: ChannelTopic) -> dict[str, Any]:
    return {
        "id": topic.id,
        "channel_id": topic.channel_id,
        "episode_code": topic.episode_code,
        "title": topic.title,
        "target_keyword": topic.target_keyword,
        "core_angle": topic.core_angle,
        "rationale": topic.rationale,
        "outline_text": topic.outline_text,
        "status": topic.status,
        "voice_task_id": topic.voice_task_id,
        "position": topic.position,
        "created_at": topic.created_at,
        "updated_at": topic.updated_at,
    }


def serialize_channel(
    session: Session,
    channel: Channel,
    *,
    voice_names: dict[str, str] | None = None,
    shared_voice_counts: dict[str, int] | None = None,
    prompt_counts: dict[str, int] | None = None,
    ready_channel_ids: set[str] | None = None,
    topic_counts: dict[str, int] | None = None,
) -> dict[str, Any]:
    voice_name = ""
    shared_voice_count = 0
    if channel.voice_profile_id:
        if voice_names is not None:
            voice_name = voice_names.get(channel.voice_profile_id, "")
        else:
            profile = session.get(VoiceProfile, channel.voice_profile_id)
            if profile is not None:
                voice_name = profile.name
        if shared_voice_counts is not None:
            shared_voice_count = shared_voice_counts.get(channel.voice_profile_id, 0)
        else:
            shared_voice_count = int(
                session.exec(
                    select(func.count(Channel.id)).where(Channel.voice_profile_id == channel.voice_profile_id)
                ).one()
            )

    if prompt_counts is not None and ready_channel_ids is not None:
        prompts_count = prompt_counts.get(channel.id, 0)
        storyboard_prompt_ready = channel.id in ready_channel_ids
    else:
        prompts = session.exec(
            select(ChannelPrompt)
            .where(ChannelPrompt.channel_id == channel.id)
            .order_by(ChannelPrompt.position, ChannelPrompt.id)
        ).all()
        prompts_count = len(prompts)
        storyboard_prompt_ready = any(
            p.role == "storyboard_stage1" and p.is_enabled and bool(p.content.strip())
            for p in prompts
        )

    if topic_counts is not None:
        topics_count = topic_counts.get(channel.id, 0)
    else:
        topics_count = int(
            session.exec(select(func.count(ChannelTopic.id)).where(ChannelTopic.channel_id == channel.id)).one()
        )

    style_bible_file = channel_asset_path(channel, "style_bible")
    template_file = channel_asset_path(channel, "template_xlsx")
    topic_file = channel_asset_path(channel, "topic_file")

    return {
        "id": channel.id,
        "code": channel.code,
        "name": channel.name,
        "display_title": channel.display_title,
        "description": channel.description,
        "language": channel.language,
        "aspect_ratio": channel.aspect_ratio,
        "voice_profile_id": channel.voice_profile_id,
        "voice_profile_name": voice_name,
        "shared_voice_channel_count": shared_voice_count,
        "style_bible_filename": channel.style_bible_filename if style_bible_file else "",
        "has_style_bible": style_bible_file is not None,
        "topic_file_filename": channel.topic_file_filename if topic_file else "",
        "has_topic_file": topic_file is not None,
        "template_xlsx_filename": channel.template_xlsx_filename if template_file else "",
        "has_template_xlsx": template_file is not None,
        "cli_provider": channel.cli_provider,
        "auto_trigger_stage1": bool(channel.auto_trigger_stage1),
        "auto_continue_deepseek": bool(channel.auto_continue_deepseek),
        "storyboard_defaults": parse_storyboard_defaults(channel.storyboard_defaults_json),
        "storyboard_prompt_ready": storyboard_prompt_ready,
        "prompts_count": prompts_count,
        "topics_count": topics_count,
        "created_at": channel.created_at,
        "updated_at": channel.updated_at,
    }


def list_channels(session: Session) -> list[dict[str, Any]]:
    rows = session.exec(select(Channel).order_by(Channel.created_at, Channel.id)).all()
    if not rows:
        return []
    channel_ids = [row.id for row in rows]
    voice_ids = {row.voice_profile_id for row in rows if row.voice_profile_id}

    voice_names: dict[str, str] = {}
    if voice_ids:
        for vid, vname in session.exec(
            select(VoiceProfile.id, VoiceProfile.name).where(VoiceProfile.id.in_(voice_ids))
        ).all():
            voice_names[str(vid)] = str(vname)

    shared_voice_counts: dict[str, int] = {}
    for row in rows:
        if row.voice_profile_id:
            shared_voice_counts[row.voice_profile_id] = shared_voice_counts.get(row.voice_profile_id, 0) + 1

    prompt_counts: dict[str, int] = {
        str(cid): int(cnt)
        for cid, cnt in session.exec(
            select(ChannelPrompt.channel_id, func.count(ChannelPrompt.id))
            .where(ChannelPrompt.channel_id.in_(channel_ids))
            .group_by(ChannelPrompt.channel_id)
        ).all()
    }
    ready_channel_ids: set[str] = {
        str(cid)
        for cid in session.exec(
            select(ChannelPrompt.channel_id)
            .where(
                ChannelPrompt.channel_id.in_(channel_ids),
                ChannelPrompt.role == "storyboard_stage1",
                ChannelPrompt.is_enabled == True,  # noqa: E712
                func.length(func.trim(ChannelPrompt.content)) > 0,
            )
            .distinct()
        ).all()
    }
    topic_counts: dict[str, int] = {
        str(cid): int(cnt)
        for cid, cnt in session.exec(
            select(ChannelTopic.channel_id, func.count(ChannelTopic.id))
            .where(ChannelTopic.channel_id.in_(channel_ids))
            .group_by(ChannelTopic.channel_id)
        ).all()
    }

    return [
        serialize_channel(
            session,
            row,
            voice_names=voice_names,
            shared_voice_counts=shared_voice_counts,
            prompt_counts=prompt_counts,
            ready_channel_ids=ready_channel_ids,
            topic_counts=topic_counts,
        )
        for row in rows
    ]


def create_channel(
    session: Session,
    *,
    name: str,
    code: str | None = None,
    display_title: str = "",
    description: str = "",
    language: str = "en",
    aspect_ratio: str = "16:9",
    voice_profile_id: str | None = None,
    cli_provider: str = "codex",
    auto_trigger_stage1: bool = False,
    auto_continue_deepseek: bool = False,
    storyboard_defaults: dict[str, Any] | None = None,
) -> Channel:
    clean_name = name.strip()
    if not clean_name:
        raise HTTPException(400, "请输入频道名称")
    if cli_provider not in CHANNEL_CLI_PROVIDERS:
        raise HTTPException(400, f"不支持的 CLI 执行器：{cli_provider}")

    begin_immediate(session)
    existing_name = session.exec(select(Channel).where(Channel.name == clean_name)).first()
    if existing_name is not None:
        raise HTTPException(409, f"频道名称「{clean_name}」已存在")

    resolved_code = _resolve_unique_code(session, (code or "").strip() or clean_name)
    resolved_voice_id = _validate_voice_profile_exists(session, voice_profile_id)
    merged_defaults = parse_storyboard_defaults(json.dumps(storyboard_defaults or {}))

    now = utc_now_iso()
    channel = Channel(
        id=new_record_id(session, Channel),
        code=resolved_code,
        name=clean_name,
        display_title=display_title.strip(),
        description=description.strip(),
        language=(language or "en").strip() or "en",
        aspect_ratio=(aspect_ratio or "16:9").strip() or "16:9",
        voice_profile_id=resolved_voice_id,
        cli_provider=cli_provider,
        auto_trigger_stage1=bool(auto_trigger_stage1),
        auto_continue_deepseek=bool(auto_continue_deepseek),
        storyboard_defaults_json=json.dumps(merged_defaults, ensure_ascii=False),
        created_at=now,
        updated_at=now,
    )
    session.add(channel)
    session.commit()
    session.refresh(channel)
    return channel


def update_channel(
    session: Session,
    channel_id: str,
    updates: dict[str, Any],
) -> Channel:
    begin_immediate(session)
    channel = get_channel_or_404(session, channel_id)

    if "name" in updates and updates["name"] is not None:
        clean_name = str(updates["name"]).strip()
        if not clean_name:
            raise HTTPException(400, "请输入频道名称")
        conflict = session.exec(
            select(Channel).where(Channel.name == clean_name, Channel.id != channel.id)
        ).first()
        if conflict is not None:
            raise HTTPException(409, f"频道名称「{clean_name}」已存在")
        channel.name = clean_name

    if "code" in updates and updates["code"] is not None:
        raw_code = str(updates["code"]).strip()
        if not re.search(r"[a-zA-Z0-9]", raw_code):
            raise HTTPException(400, "频道代号需包含字母或数字")
        clean_code = slugify_channel_code(raw_code)
        conflict = session.exec(
            select(Channel).where(Channel.code == clean_code, Channel.id != channel.id)
        ).first()
        if conflict is not None:
            raise HTTPException(409, f"频道代号「{clean_code}」已存在")
        channel.code = clean_code

    if "display_title" in updates and updates["display_title"] is not None:
        channel.display_title = str(updates["display_title"]).strip()
    if "description" in updates and updates["description"] is not None:
        channel.description = str(updates["description"]).strip()
    if "language" in updates and updates["language"] is not None:
        channel.language = str(updates["language"]).strip() or "en"
    if "aspect_ratio" in updates and updates["aspect_ratio"] is not None:
        channel.aspect_ratio = str(updates["aspect_ratio"]).strip() or "16:9"
    if "voice_profile_id" in updates:
        channel.voice_profile_id = _validate_voice_profile_exists(session, updates["voice_profile_id"])
    if "cli_provider" in updates and updates["cli_provider"] is not None:
        provider = str(updates["cli_provider"]).strip()
        if provider not in CHANNEL_CLI_PROVIDERS:
            raise HTTPException(400, f"不支持的 CLI 执行器：{provider}")
        channel.cli_provider = provider
    if "auto_trigger_stage1" in updates and updates["auto_trigger_stage1"] is not None:
        channel.auto_trigger_stage1 = bool(updates["auto_trigger_stage1"])
    if "auto_continue_deepseek" in updates and updates["auto_continue_deepseek"] is not None:
        channel.auto_continue_deepseek = bool(updates["auto_continue_deepseek"])
    if "storyboard_defaults" in updates and updates["storyboard_defaults"] is not None:
        merged = parse_storyboard_defaults(json.dumps(updates["storyboard_defaults"]))
        channel.storyboard_defaults_json = json.dumps(merged, ensure_ascii=False)

    channel.updated_at = utc_now_iso()
    session.add(channel)
    session.commit()
    session.refresh(channel)
    return channel


def delete_channel(session: Session, channel_id: str) -> None:
    begin_immediate(session)
    channel = get_channel_or_404(session, channel_id)
    folder = channel_dir(channel.id)
    session.delete(channel)
    session.commit()
    if folder.exists():
        shutil.rmtree(folder, ignore_errors=True)


def save_channel_asset(
    session: Session,
    channel_id: str,
    kind: str,
    filename: str,
    data: bytes,
) -> Channel:
    if kind not in ALLOWED_ASSET_EXTENSIONS:
        raise HTTPException(400, f"不支持的频道资产类型：{kind}")
    if not data or len(data) > MAX_ASSET_BYTES:
        raise HTTPException(422, "文件不能为空且不能超过 20 MB")
    raw_name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    suffix = Path(raw_name).suffix.lower()
    if suffix not in ALLOWED_ASSET_EXTENSIONS[kind]:
        allowed = ", ".join(sorted(ALLOWED_ASSET_EXTENSIONS[kind]))
        raise HTTPException(400, f"文件格式不受支持，仅允许：{allowed}")

    safe_stem = safe_file_stem(Path(raw_name).stem, kind)
    safe_filename = f"{safe_stem}{suffix}"

    # Perform large disk write outside SQLite BEGIN IMMEDIATE write lock.
    existing_channel = get_channel_or_404(session, channel_id)
    target_dir = channel_dir(existing_channel.id) / ASSET_SUBDIRS[kind]
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = ensure_inside_workspace(target_dir / safe_filename, get_settings().workspace_dir)
    had_same_target = target_path.is_file()
    write_bytes_atomic(target_path, data)
    session.rollback()

    begin_immediate(session)
    try:
        channel = get_channel_or_404(session, channel_id)
        previous = channel_asset_path(channel, kind)
        if kind == "style_bible":
            channel.style_bible_filename = safe_filename
        elif kind == "template_xlsx":
            channel.template_xlsx_filename = safe_filename
        elif kind == "topic_file":
            channel.topic_file_filename = safe_filename
        channel.updated_at = utc_now_iso()
        session.add(channel)
        session.commit()
        session.refresh(channel)
    except Exception:
        session.rollback()
        if not had_same_target:
            target_path.unlink(missing_ok=True)
        raise

    if previous is not None and previous != target_path and previous.is_file():
        previous.unlink(missing_ok=True)
    return channel


def delete_channel_asset(session: Session, channel_id: str, kind: str) -> Channel:
    if kind not in ASSET_SUBDIRS:
        raise HTTPException(400, f"不支持的频道资产类型：{kind}")
    begin_immediate(session)
    channel = get_channel_or_404(session, channel_id)
    existing = channel_asset_path(channel, kind)
    if kind == "style_bible":
        channel.style_bible_filename = ""
    elif kind == "template_xlsx":
        channel.template_xlsx_filename = ""
    elif kind == "topic_file":
        channel.topic_file_filename = ""
    channel.updated_at = utc_now_iso()
    session.add(channel)
    session.commit()
    session.refresh(channel)
    if existing is not None and existing.is_file():
        existing.unlink(missing_ok=True)
    return channel


def _enforce_single_enabled_role(
    session: Session,
    channel_id: str,
    role: str,
    *,
    exclude_prompt_id: str | None = None,
) -> None:
    if role == "custom":
        return
    peers = session.exec(
        select(ChannelPrompt).where(
            ChannelPrompt.channel_id == channel_id,
            ChannelPrompt.role == role,
            ChannelPrompt.is_enabled == True,  # noqa: E712
        )
    ).all()
    for peer in peers:
        if exclude_prompt_id is not None and peer.id == exclude_prompt_id:
            continue
        peer.is_enabled = False
        session.add(peer)


def list_channel_prompts(session: Session, channel_id: str) -> list[dict[str, Any]]:
    get_channel_or_404(session, channel_id)
    rows = session.exec(
        select(ChannelPrompt)
        .where(ChannelPrompt.channel_id == channel_id)
        .order_by(ChannelPrompt.position, ChannelPrompt.id)
    ).all()
    return [serialize_prompt(row) for row in rows]


def get_active_prompt_by_role(session: Session, channel_id: str, role: str) -> ChannelPrompt | None:
    return session.exec(
        select(ChannelPrompt)
        .where(
            ChannelPrompt.channel_id == channel_id,
            ChannelPrompt.role == role,
            ChannelPrompt.is_enabled == True,  # noqa: E712
        )
        .order_by(ChannelPrompt.position, ChannelPrompt.id)
    ).first()


def create_channel_prompt(
    session: Session,
    channel_id: str,
    *,
    role: str,
    title: str,
    content: str,
    usage_notes: str = "",
    required_inputs: list[str] | None = None,
    output_contract: str = "custom",
    is_enabled: bool = True,
) -> ChannelPrompt:
    if role not in CHANNEL_PROMPT_ROLES:
        raise HTTPException(400, f"不支持的提示词角色：{role}")
    if output_contract not in CHANNEL_OUTPUT_CONTRACTS:
        raise HTTPException(400, f"不支持的输出契约：{output_contract}")
    if not title.strip():
        raise HTTPException(400, "请输入提示词名称")
    if not content.strip():
        raise HTTPException(400, "请输入提示词内容")

    begin_immediate(session)
    get_channel_or_404(session, channel_id)
    last_pos = session.exec(
        select(func.max(ChannelPrompt.position)).where(ChannelPrompt.channel_id == channel_id)
    ).one()
    next_pos = 0 if last_pos is None else int(last_pos) + 1

    if is_enabled:
        _enforce_single_enabled_role(session, channel_id, role)

    prompt = ChannelPrompt(
        id=new_record_id(session, ChannelPrompt),
        channel_id=channel_id,
        role=role,
        title=title.strip(),
        usage_notes=(usage_notes or "").strip(),
        content=content,
        required_inputs_json=json.dumps([str(x).strip() for x in (required_inputs or []) if str(x).strip()]),
        output_contract=output_contract,
        is_enabled=bool(is_enabled),
        position=next_pos,
        updated_at=utc_now_iso(),
    )
    session.add(prompt)
    session.commit()
    session.refresh(prompt)
    return prompt


def update_channel_prompt(
    session: Session,
    channel_id: str,
    prompt_id: str,
    updates: dict[str, Any],
) -> ChannelPrompt:
    begin_immediate(session)
    get_channel_or_404(session, channel_id)
    prompt = session.get(ChannelPrompt, prompt_id)
    if prompt is None or prompt.channel_id != channel_id:
        raise HTTPException(404, "频道提示词不存在")

    if "role" in updates and updates["role"] is not None:
        role = str(updates["role"]).strip()
        if role not in CHANNEL_PROMPT_ROLES:
            raise HTTPException(400, f"不支持的提示词角色：{role}")
        prompt.role = role
    if "title" in updates and updates["title"] is not None:
        clean_title = str(updates["title"]).strip()
        if not clean_title:
            raise HTTPException(400, "请输入提示词名称")
        prompt.title = clean_title
    if "content" in updates and updates["content"] is not None:
        if not str(updates["content"]).strip():
            raise HTTPException(400, "请输入提示词内容")
        prompt.content = str(updates["content"])
    if "usage_notes" in updates and updates["usage_notes"] is not None:
        prompt.usage_notes = str(updates["usage_notes"]).strip()
    if "required_inputs" in updates and updates["required_inputs"] is not None:
        prompt.required_inputs_json = json.dumps(
            [str(x).strip() for x in updates["required_inputs"] if str(x).strip()]
        )
    if "output_contract" in updates and updates["output_contract"] is not None:
        contract = str(updates["output_contract"]).strip()
        if contract not in CHANNEL_OUTPUT_CONTRACTS:
            raise HTTPException(400, f"不支持的输出契约：{contract}")
        prompt.output_contract = contract
    if "is_enabled" in updates and updates["is_enabled"] is not None:
        prompt.is_enabled = bool(updates["is_enabled"])
    if "position" in updates and updates["position"] is not None:
        prompt.position = int(updates["position"])

    if prompt.is_enabled:
        _enforce_single_enabled_role(session, channel_id, prompt.role, exclude_prompt_id=prompt.id)

    prompt.updated_at = utc_now_iso()
    session.add(prompt)
    session.commit()
    session.refresh(prompt)
    return prompt


def delete_channel_prompt(session: Session, channel_id: str, prompt_id: str) -> None:
    begin_immediate(session)
    get_channel_or_404(session, channel_id)
    prompt = session.get(ChannelPrompt, prompt_id)
    if prompt is None or prompt.channel_id != channel_id:
        raise HTTPException(404, "频道提示词不存在")
    session.delete(prompt)
    session.commit()


def list_channel_topics(session: Session, channel_id: str) -> list[dict[str, Any]]:
    get_channel_or_404(session, channel_id)
    rows = session.exec(
        select(ChannelTopic)
        .where(ChannelTopic.channel_id == channel_id)
        .order_by(ChannelTopic.position, ChannelTopic.created_at, ChannelTopic.id)
    ).all()
    return [serialize_topic(row) for row in rows]


def create_channel_topic(
    session: Session,
    channel_id: str,
    *,
    title: str,
    episode_code: str = "",
    target_keyword: str = "",
    core_angle: str = "",
    rationale: str = "",
    outline_text: str = "",
    status: str = "planned",
) -> ChannelTopic:
    if not title.strip():
        raise HTTPException(400, "请输入选题标题")
    if status not in CHANNEL_TOPIC_STATUSES:
        raise HTTPException(400, f"不支持的选题状态：{status}")

    begin_immediate(session)
    get_channel_or_404(session, channel_id)
    last_pos = session.exec(
        select(func.max(ChannelTopic.position)).where(ChannelTopic.channel_id == channel_id)
    ).one()
    next_pos = 0 if last_pos is None else int(last_pos) + 1
    now = utc_now_iso()
    topic = ChannelTopic(
        id=new_record_id(session, ChannelTopic),
        channel_id=channel_id,
        episode_code=episode_code.strip(),
        title=title.strip(),
        target_keyword=target_keyword.strip(),
        core_angle=core_angle.strip(),
        rationale=rationale.strip(),
        outline_text=outline_text.strip(),
        status=status,
        position=next_pos,
        created_at=now,
        updated_at=now,
    )
    session.add(topic)
    session.commit()
    session.refresh(topic)
    return topic


def update_channel_topic(
    session: Session,
    channel_id: str,
    topic_id: str,
    updates: dict[str, Any],
) -> ChannelTopic:
    begin_immediate(session)
    get_channel_or_404(session, channel_id)
    topic = session.get(ChannelTopic, topic_id)
    if topic is None or topic.channel_id != channel_id:
        raise HTTPException(404, "选题记录不存在")

    for field in ("episode_code", "target_keyword", "core_angle", "rationale", "outline_text"):
        if field in updates and updates[field] is not None:
            setattr(topic, field, str(updates[field]).strip())
    if "title" in updates and updates["title"] is not None:
        clean_title = str(updates["title"]).strip()
        if not clean_title:
            raise HTTPException(400, "请输入选题标题")
        topic.title = clean_title
    if "status" in updates and updates["status"] is not None:
        status = str(updates["status"]).strip()
        if status not in CHANNEL_TOPIC_STATUSES:
            raise HTTPException(400, f"不支持的选题状态：{status}")
        topic.status = status
    if "voice_task_id" in updates:
        clean_vt_id = (str(updates["voice_task_id"]).strip() or None) if updates["voice_task_id"] else None
        if clean_vt_id is not None and session.get(VoiceGenerationTask, clean_vt_id) is None:
            raise HTTPException(400, "所选配音任务不存在")
        topic.voice_task_id = clean_vt_id
    topic.updated_at = utc_now_iso()
    session.add(topic)
    session.commit()
    session.refresh(topic)
    return topic


def delete_channel_topic(session: Session, channel_id: str, topic_id: str) -> None:
    begin_immediate(session)
    get_channel_or_404(session, channel_id)
    topic = session.get(ChannelTopic, topic_id)
    if topic is None or topic.channel_id != channel_id:
        raise HTTPException(404, "选题记录不存在")
    session.delete(topic)
    session.commit()


def export_channel_bundle(session: Session, channel_id: str) -> dict[str, Any]:
    channel = get_channel_or_404(session, channel_id)
    prompts = list_channel_prompts(session, channel_id)
    topics = list_channel_topics(session, channel_id)
    return {
        "format": CHANNEL_BUNDLE_FORMAT,
        "version": CHANNEL_BUNDLE_VERSION,
        "exported_at": utc_now_iso(),
        "channels": [
            {
                "code": channel.code,
                "name": channel.name,
                "display_title": channel.display_title,
                "description": channel.description,
                "language": channel.language,
                "aspect_ratio": channel.aspect_ratio,
                "defaults": {
                    "cli_provider": channel.cli_provider,
                    "auto_trigger_stage1": bool(channel.auto_trigger_stage1),
                    "auto_continue_deepseek": bool(channel.auto_continue_deepseek),
                    "storyboard_defaults": parse_storyboard_defaults(channel.storyboard_defaults_json),
                },
                "assets": {
                    "style_bible_filename": channel.style_bible_filename,
                    "template_xlsx_filename": channel.template_xlsx_filename,
                    "topic_file_filename": channel.topic_file_filename,
                },
                "prompts": [
                    {
                        "role": p["role"],
                        "title": p["title"],
                        "usage_notes": p["usage_notes"],
                        "required_inputs": p["required_inputs"],
                        "output_contract": p["output_contract"],
                        "is_enabled": p["is_enabled"],
                        "content": p["content"],
                    }
                    for p in prompts
                ],
                "topics": [
                    {
                        "episode_code": t["episode_code"],
                        "title": t["title"],
                        "target_keyword": t["target_keyword"],
                        "core_angle": t["core_angle"],
                        "rationale": t["rationale"],
                        "outline_text": t["outline_text"],
                        "status": t["status"],
                    }
                    for t in topics
                ],
            }
        ],
    }


def normalize_import_bundle(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize either v2 channel bundle or legacy v1 prompt-categories bundle into a canonical structure."""
    if not isinstance(raw, dict):
        raise HTTPException(400, "导入 JSON 顶层必须是对象")

    fmt = str(raw.get("format") or "").strip()
    version = raw.get("version")

    normalized_channels: list[dict[str, Any]] = []
    source_format = ""

    if fmt == CHANNEL_BUNDLE_FORMAT and version == CHANNEL_BUNDLE_VERSION:
        source_format = "channel_bundle_v2"
        items = raw.get("channels")
        if not isinstance(items, list) or not items:
            raise HTTPException(400, "频道包中缺少有效的 channels 列表")
        for item in items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                raise HTTPException(400, "导入文件中包含空白频道名称")
            prompts_out: list[dict[str, Any]] = []
            for p in item.get("prompts") or []:
                if not isinstance(p, dict):
                    continue
                title = str(p.get("title") or "").strip()
                content = str(p.get("content") or "")
                if not title or not content.strip():
                    raise HTTPException(400, f"频道「{name}」包含空白提示词标题或内容")
                role = str(p.get("role") or "").strip()
                inferred_role, inferred_inputs, inferred_contract = infer_prompt_role_and_meta(
                    title, str(p.get("usage_notes") or ""), content
                )
                if role not in CHANNEL_PROMPT_ROLES:
                    role = inferred_role
                req_inputs = p.get("required_inputs")
                if not isinstance(req_inputs, list):
                    req_inputs = inferred_inputs
                contract = str(p.get("output_contract") or "").strip()
                if contract not in CHANNEL_OUTPUT_CONTRACTS:
                    contract = inferred_contract
                prompts_out.append(
                    {
                        "role": role,
                        "title": title,
                        "usage_notes": str(p.get("usage_notes") or "").strip(),
                        "required_inputs": [str(x) for x in req_inputs],
                        "output_contract": contract,
                        "is_enabled": bool(p.get("is_enabled", True)),
                        "content": content,
                    }
                )
            defaults = item.get("defaults") if isinstance(item.get("defaults"), dict) else {}
            normalized_channels.append(
                {
                    "code": slugify_channel_code(str(item.get("code") or name)),
                    "name": name,
                    "display_title": str(item.get("display_title") or "").strip(),
                    "description": str(item.get("description") or "").strip(),
                    "language": str(item.get("language") or "en").strip() or "en",
                    "aspect_ratio": str(item.get("aspect_ratio") or "16:9").strip() or "16:9",
                    "cli_provider": (
                        str(defaults.get("cli_provider"))
                        if defaults.get("cli_provider") in CHANNEL_CLI_PROVIDERS
                        else "codex"
                    ),
                    "auto_trigger_stage1": bool(defaults.get("auto_trigger_stage1", False)),
                    "auto_continue_deepseek": bool(defaults.get("auto_continue_deepseek", False)),
                    "storyboard_defaults": parse_storyboard_defaults(
                        json.dumps(defaults.get("storyboard_defaults") or {})
                    ),
                    "prompts": prompts_out,
                    "topics": [
                        {
                            "episode_code": str(t.get("episode_code") or "").strip(),
                            "title": str(t.get("title") or "").strip(),
                            "target_keyword": str(t.get("target_keyword") or "").strip(),
                            "core_angle": str(t.get("core_angle") or "").strip(),
                            "rationale": str(t.get("rationale") or "").strip(),
                            "outline_text": str(t.get("outline_text") or "").strip(),
                            "status": (
                                str(t.get("status"))
                                if t.get("status") in CHANNEL_TOPIC_STATUSES
                                else "planned"
                            ),
                        }
                        for t in (item.get("topics") or [])
                        if isinstance(t, dict) and str(t.get("title") or "").strip()
                    ],
                }
            )
    elif fmt == LEGACY_CATEGORY_BUNDLE_FORMAT and version == LEGACY_CATEGORY_BUNDLE_VERSION:
        source_format = "prompt_categories_v1"
        categories = raw.get("categories")
        if not isinstance(categories, list) or not categories:
            raise HTTPException(400, "旧版提示词分类文件中缺少 categories 列表")
        for cat in categories:
            if not isinstance(cat, dict):
                continue
            name = str(cat.get("name") or "").strip()
            if not name:
                raise HTTPException(400, "导入文件中包含空白分类名称")
            prompts_out = []
            for p in cat.get("prompts") or []:
                if not isinstance(p, dict):
                    continue
                title = str(p.get("title") or "").strip()
                content = str(p.get("content") or "")
                notes = str(p.get("usage_notes") or "").strip()
                if not title or not content.strip():
                    raise HTTPException(400, f"分类「{name}」包含空白提示词标题或内容")
                role, req_inputs, contract = infer_prompt_role_and_meta(title, notes, content)
                prompts_out.append(
                    {
                        "role": role,
                        "title": title,
                        "usage_notes": notes,
                        "required_inputs": req_inputs,
                        "output_contract": contract,
                        "is_enabled": True,
                        "content": content,
                    }
                )
            normalized_channels.append(
                {
                    "code": slugify_channel_code(name),
                    "name": name,
                    "display_title": "",
                    "description": f"从提示词分类「{name}」标准化导入",
                    "language": "en",
                    "aspect_ratio": "16:9",
                    "cli_provider": "codex",
                    "auto_trigger_stage1": False,
                    "auto_continue_deepseek": False,
                    "storyboard_defaults": dict(DEFAULT_STORYBOARD_DEFAULTS),
                    "prompts": prompts_out,
                    "topics": [],
                }
            )
    else:
        raise HTTPException(
            400,
            "导入文件格式不受支持：请上传 TubeAiFolw 频道包 (v2) 或提示词分类导出文件 (v1)",
        )

    return {
        "source_format": source_format,
        "channels": normalized_channels,
    }


def import_channel_bundle(
    session: Session,
    raw: dict[str, Any],
    *,
    target_channel_id: str | None = None,
    replace_prompts: bool = False,
) -> dict[str, Any]:
    normalized = normalize_import_bundle(raw)
    items = normalized["channels"]

    if target_channel_id:
        if len(items) != 1:
            raise HTTPException(400, "导入到指定已有频道时，文件只能包含 1 个频道/分类")

    begin_immediate(session)
    imported_channels: list[dict[str, Any]] = []
    renamed: list[dict[str, str]] = []

    for item in items:
        if target_channel_id:
            channel = get_channel_or_404(session, target_channel_id)
            if replace_prompts:
                old_prompts = session.exec(
                    select(ChannelPrompt).where(ChannelPrompt.channel_id == channel.id)
                ).all()
                for row in old_prompts:
                    session.delete(row)
                session.flush()
        else:
            resolved_name = _resolve_unique_name(session, item["name"])
            if resolved_name != item["name"]:
                renamed.append({"original": item["name"], "resolved": resolved_name})
            resolved_code = _resolve_unique_code(session, item.get("code") or resolved_name)
            now = utc_now_iso()
            channel = Channel(
                id=new_record_id(session, Channel),
                code=resolved_code,
                name=resolved_name,
                display_title=item.get("display_title", ""),
                description=item.get("description", ""),
                language=item.get("language", "en"),
                aspect_ratio=item.get("aspect_ratio", "16:9"),
                cli_provider=item.get("cli_provider", "codex"),
                auto_trigger_stage1=bool(item.get("auto_trigger_stage1", False)),
                auto_continue_deepseek=bool(item.get("auto_continue_deepseek", False)),
                storyboard_defaults_json=json.dumps(
                    parse_storyboard_defaults(json.dumps(item.get("storyboard_defaults") or {})),
                    ensure_ascii=False,
                ),
                created_at=now,
                updated_at=now,
            )
            session.add(channel)
            session.flush()

        last_prompt_pos = session.exec(
            select(func.max(ChannelPrompt.position)).where(ChannelPrompt.channel_id == channel.id)
        ).one()
        next_prompt_pos = 0 if last_prompt_pos is None else int(last_prompt_pos) + 1
        seen_enabled_roles: set[str] = set()

        for p in item.get("prompts") or []:
            role = p["role"]
            is_enabled = bool(p.get("is_enabled", True))
            if role != "custom" and is_enabled:
                if role in seen_enabled_roles:
                    is_enabled = False
                else:
                    _enforce_single_enabled_role(session, channel.id, role)
                    seen_enabled_roles.add(role)
            prompt_row = ChannelPrompt(
                id=new_record_id(session, ChannelPrompt),
                channel_id=channel.id,
                role=role,
                title=p["title"],
                usage_notes=p.get("usage_notes", ""),
                content=p["content"],
                required_inputs_json=json.dumps(p.get("required_inputs") or []),
                output_contract=p.get("output_contract", "custom"),
                is_enabled=is_enabled,
                position=next_prompt_pos,
                updated_at=utc_now_iso(),
            )
            next_prompt_pos += 1
            session.add(prompt_row)
            session.flush()

        last_topic_pos = session.exec(
            select(func.max(ChannelTopic.position)).where(ChannelTopic.channel_id == channel.id)
        ).one()
        next_topic_pos = 0 if last_topic_pos is None else int(last_topic_pos) + 1
        now = utc_now_iso()
        for t in item.get("topics") or []:
            topic_row = ChannelTopic(
                id=new_record_id(session, ChannelTopic),
                channel_id=channel.id,
                episode_code=t.get("episode_code", ""),
                title=t["title"],
                target_keyword=t.get("target_keyword", ""),
                core_angle=t.get("core_angle", ""),
                rationale=t.get("rationale", ""),
                outline_text=t.get("outline_text", ""),
                status=t.get("status", "planned"),
                position=next_topic_pos,
                created_at=now,
                updated_at=now,
            )
            next_topic_pos += 1
            session.add(topic_row)
            session.flush()

        imported_channels.append(serialize_channel(session, channel))

    session.commit()
    return {
        "source_format": normalized["source_format"],
        "channels": imported_channels,
        "renamed": renamed,
    }


def resolve_channel_for_voice_task(
    session: Session,
    voice: VoiceGenerationTask,
) -> tuple[Channel | None, str]:
    """Resolve the target Channel for a completed VoiceGenerationTask.

    Returns (channel_or_none, reason_code):
    - "explicit": voice.channel_id explicitly points to a channel
    - "unique_voice_profile": voice.voice_profile_id is bound to exactly 1 channel
    - "ambiguous_voice_profile": voice.voice_profile_id is shared by multiple channels (skip auto-trigger)
    - "unbound_voice_profile": no channel bound
    """
    if voice.channel_id:
        channel = session.get(Channel, voice.channel_id)
        if channel is not None:
            return channel, "explicit"

    if voice.voice_profile_id:
        matches = session.exec(
            select(Channel).where(Channel.voice_profile_id == voice.voice_profile_id)
        ).all()
        if len(matches) == 1:
            return matches[0], "unique_voice_profile"
        if len(matches) > 1:
            return None, "ambiguous_voice_profile"
    return None, "unbound_voice_profile"
