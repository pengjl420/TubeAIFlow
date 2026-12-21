from sqlalchemy import Index
from sqlmodel import Field, SQLModel

from app.shared.time import utc_now_iso


class VoiceGenerationTask(SQLModel, table=True):
    __tablename__ = "voice_generation_tasks"
    __table_args__ = (
        Index("uq_voice_generation_tasks_plan", "plan_id", unique=True),
        Index("ix_voice_generation_tasks_dispatch", "status", "queue_sequence", "created_at"),
        Index("ix_voice_generation_tasks_profile", "voice_profile_id"),
        Index("ix_voice_generation_tasks_queue", "queue_sequence"),
    )

    id: str = Field(primary_key=True)
    plan_id: str | None = Field(default=None, foreign_key="video_plans.id")
    channel_id: str | None = Field(default=None, foreign_key="channels.id", ondelete="SET NULL")
    voice_profile_id: str
    voice_profile_name: str
    text: str
    output_filename: str
    display_name: str | None = None
    release_date: str | None = None
    cloud_config_json: str = Field(default="", sa_column_kwargs={"server_default": ""})
    workspace: str | None = None
    output_path: str | None = None
    duration: float | None = None
    status: str = "queued"
    queue_sequence: int
    attempt_count: int = 0
    error_message: str | None = None
    subtitle_status: str | None = None
    subtitle_error: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
    started_at: str | None = None
    finished_at: str | None = None
