from sqlalchemy import Index
from sqlmodel import Field, SQLModel

from app.shared.time import utc_now_iso


STORYBOARD_TASK_STAGE1_STATUSES = ("stage1_queued", "stage1_running", "stage1_validating")
STORYBOARD_TASK_PAUSED_STATUSES = ("stage1_ready",)
STORYBOARD_TASK_ACTIVE_STATUSES = (
    "stage1_queued",
    "stage1_running",
    "stage1_validating",
    "queued",
    "running",
)
STORYBOARD_TASK_TERMINAL_STATUSES = ("succeeded", "needs_review", "failed", "cancelled")


class StoryboardGenerationTask(SQLModel, table=True):
    __tablename__ = "storyboard_generation_tasks"
    __table_args__ = (
        Index("ix_storyboard_tasks_status_created", "status", "created_at"),
        Index("ix_storyboard_tasks_voice_task", "voice_task_id"),
        Index("ix_storyboard_tasks_book_id", "book_id"),
        Index("ix_storyboard_tasks_channel_id", "channel_id"),
    )

    id: str = Field(primary_key=True)
    # "upload" (UI upload) | "local_ai" (local AI file) | "cli_auto" | "cli_manual" | "api"
    source_type: str = Field(default="upload")
    source_filename: str
    project_title: str = ""
    channel_id: str | None = Field(
        default=None,
        foreign_key="channels.id",
        ondelete="SET NULL",
    )
    voice_task_id: str | None = Field(
        default=None,
        foreign_key="voice_generation_tasks.id",
        ondelete="SET NULL",
    )
    book_id: str | None = Field(
        default=None,
        foreign_key="shot_books.id",
        ondelete="SET NULL",
    )
    workspace: str = ""
    stage1_provider: str = "upload"
    auto_continue_deepseek: bool = True
    stage1_attempts: int = 0
    stage1_session_id: str | None = None
    stage1_summary_json: str | None = None
    stage1_path: str = ""
    srt_path: str | None = None
    output_xlsx_path: str | None = None
    # queued | running | needs_review | succeeded | failed | cancelled
    status: str = "queued"
    cancelling: bool = False
    auto_import: bool = True
    routing_mode: str = "hybrid"
    batch_size: int = 15
    concurrency: int = 3
    max_repair_rounds: int = 2
    resume: bool = True
    options_json: str = "{}"
    shots_count: int = 0
    cues_count: int = 0
    assets_count: int = 0
    hero_shots_count: int = 0
    completed_batches: int = 0
    total_batches: int = 0
    error_count: int = 0
    warning_count: int = 0
    result_json: str | None = None
    logs_json: str = "[]"
    error_message: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
    started_at: str | None = None
    finished_at: str | None = None
