from __future__ import annotations

from sqlalchemy import Index
from sqlmodel import Field, SQLModel

from app.shared.time import utc_now_iso


CHANNEL_PROMPT_ROLES: tuple[str, ...] = (
    "outline_plan",
    "script_batch_1_3",
    "script_batch_4_6",
    "script_batch_7_9",
    "spoken_polish",
    "storyboard_stage1",
    "publish_kit",
    "thumbnail_gen",
    "custom",
)

CHANNEL_PROMPT_ROLE_LABELS: dict[str, str] = {
    "outline_plan": "内容大纲策划",
    "script_batch_1_3": "第1-3章生成",
    "script_batch_4_6": "第4-6章生成",
    "script_batch_7_9": "第7-9章生成",
    "spoken_polish": "口语化优化",
    "storyboard_stage1": "分镜头策划 (Stage 1)",
    "publish_kit": "发布套件生成",
    "thumbnail_gen": "封面生成",
    "custom": "自定义提示词",
}

CHANNEL_OUTPUT_CONTRACTS: tuple[str, ...] = (
    "stage1_master_json",
    "publish_kit_json",
    "markdown",
    "plain_text",
    "image",
    "custom",
)

CHANNEL_TOPIC_STATUSES: tuple[str, ...] = (
    "planned",
    "scripting",
    "voiced",
    "producing",
    "published",
)

CHANNEL_CLI_PROVIDERS: tuple[str, ...] = (
    "codex",
    "antigravity",
    "inherit_global",
)


class Channel(SQLModel, table=True):
    __tablename__ = "channels"
    __table_args__ = (
        Index("uq_channels_code", "code", unique=True),
        Index("uq_channels_name", "name", unique=True),
        Index("ix_channels_voice_profile", "voice_profile_id"),
    )

    id: str = Field(primary_key=True)
    code: str
    name: str
    display_title: str = ""
    description: str = ""
    language: str = "en"
    aspect_ratio: str = "16:9"
    # Intentionally non-unique: multiple channels may share the same voice profile.
    voice_profile_id: str | None = Field(default=None)
    style_bible_filename: str = ""
    topic_file_filename: str = ""
    template_xlsx_filename: str = ""
    cli_provider: str = "codex"
    auto_trigger_stage1: bool = False
    auto_continue_deepseek: bool = False
    storyboard_defaults_json: str = "{}"
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class ChannelPrompt(SQLModel, table=True):
    __tablename__ = "channel_prompts"
    __table_args__ = (
        Index("ix_channel_prompts_channel_role", "channel_id", "role"),
        Index("ix_channel_prompts_channel_pos", "channel_id", "position"),
    )

    id: str = Field(primary_key=True)
    channel_id: str = Field(foreign_key="channels.id", ondelete="CASCADE")
    role: str = "custom"
    title: str
    usage_notes: str = ""
    content: str
    required_inputs_json: str = "[]"
    output_contract: str = "custom"
    is_enabled: bool = True
    position: int = 0
    updated_at: str = Field(default_factory=utc_now_iso)


class ChannelTopic(SQLModel, table=True):
    __tablename__ = "channel_topics"
    __table_args__ = (
        Index("ix_channel_topics_channel_pos", "channel_id", "position"),
        Index("ix_channel_topics_status", "channel_id", "status"),
    )

    id: str = Field(primary_key=True)
    channel_id: str = Field(foreign_key="channels.id", ondelete="CASCADE")
    episode_code: str = ""
    title: str
    target_keyword: str = ""
    core_angle: str = ""
    rationale: str = ""
    outline_text: str = ""
    status: str = "planned"
    voice_task_id: str | None = Field(
        default=None,
        foreign_key="voice_generation_tasks.id",
        ondelete="SET NULL",
    )
    position: int = 0
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
