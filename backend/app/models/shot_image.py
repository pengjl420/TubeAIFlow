from sqlalchemy import CheckConstraint, ForeignKeyConstraint, Index, text
from sqlmodel import Field, SQLModel

from app.shared.time import utc_now_iso


ACTIVE_ASSET_STATUSES = (
    "pending", "submitting", "remote", "downloading",
    "waiting_remote", "waiting_download", "submission_unknown",
)
BATCH_GPU_STATUSES = ("images", "videos")
BATCH_MERGE_STATUSES = ("merge_pending", "merging")
BATCH_RUNNING_STATUSES = (*BATCH_GPU_STATUSES, *BATCH_MERGE_STATUSES)


class ShotImageConnection(SQLModel, table=True):
    __tablename__ = "shot_image_connections"

    port: int = Field(primary_key=True)
    credential_id: str
    ssh_password_credential_id: str = ""
    ssh_host: str = ""
    ssh_user: str = ""
    ssh_port: int = 22
    remote_port: int = 8188
    video_workflow_json: str = Field(default="", sa_column_kwargs={"server_default": ""})
    image_workflow_json: str = Field(default="", sa_column_kwargs={"server_default": ""})


class ShotGenerationDefaults(SQLModel, table=True):
    __tablename__ = "shot_generation_defaults"

    id: int = Field(default=1, primary_key=True)
    port: int = Field(foreign_key="shot_image_connections.port")


class ShotImageJob(SQLModel, table=True):
    __tablename__ = "shot_image_jobs"
    __table_args__ = (
        CheckConstraint("(shot_id IS NULL) != (asset_id IS NULL)", name="ck_shot_image_job_subject"),
        ForeignKeyConstraint(["book_id", "shot_id"], ["book_shots.book_id", "book_shots.shot_id"]),
        ForeignKeyConstraint(["book_id", "asset_id"], ["book_assets.book_id", "book_assets.asset_id"]),
        Index("ix_shot_image_job_active_asset", "book_id", "asset_id", unique=True, sqlite_where=text(
            "status IN ('pending','submitting','remote','downloading','waiting_remote',"
            "'waiting_download','submission_unknown')"
        )),
        Index("ix_shot_jobs_batch_started", "batch_id", "started_at", sqlite_where=text("started_at > 0")),
        Index("ix_shot_image_job_shot", "book_id", "shot_id", "created_at"),
        Index("ix_shot_image_job_active_shot", "book_id", "shot_id", unique=True, sqlite_where=text(
            "status IN ('pending','submitting','remote','downloading','waiting_remote',"
            "'waiting_download','submission_unknown','waiting_references')"
        )),
        Index("ix_shot_image_job_due", "status", "next_check", "created_at"),
        Index("ix_shot_image_job_archive", "status", "started_at", "created_at", "id"),
        Index("ix_shot_image_job_inflight_port", "port", sqlite_where=text(
            "status IN ('submitting','remote','waiting_remote','submission_unknown','downloading','waiting_download')"
        )),
    )

    id: str = Field(primary_key=True)
    book_id: str
    shot_id: str | None = None
    asset_id: str | None = None
    references_json: str = "[]"
    media_kind: str = Field(default="image", sa_column_kwargs={"server_default": "image"})
    video_json: str = Field(default="{}", sa_column_kwargs={"server_default": "{}"})
    port: int = Field(foreign_key="shot_image_connections.port")
    request_id: str = Field(unique=True)
    workflow_json: str
    workflow_sha256: str
    output_node: str
    workspace: str
    archive_name: str = Field(default="", sa_column_kwargs={"server_default": ""})
    status: str = "pending"
    prompt_id: str = ""
    # Shared submission identity and per-shot output survive an ambiguous POST.
    remote_client_id: str = Field(default="", sa_column_kwargs={"server_default": ""})
    remote_output_node: str = Field(default="", sa_column_kwargs={"server_default": ""})
    outputs_json: str = "[]"
    images_json: str = "[]"
    error: str = ""
    deadline: float = 0
    next_check: float = 0
    dispatch_retries: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    remote_missing_since: float = Field(default=0, sa_column_kwargs={"server_default": "0"})
    generation_retries: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    archive_retries: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    archive_attempt: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    remote_cancel_requested: bool = Field(default=False, sa_column_kwargs={"server_default": "0"})
    batch_id: str | None = Field(default=None, index=True)
    started_at: float = Field(default=0, sa_column_kwargs={"server_default": "0"})
    finished_at: float = Field(default=0, sa_column_kwargs={"server_default": "0"})
    remote_elapsed_ms: int | None = None
    created_at: str = Field(default_factory=utc_now_iso)


class PendingExportCleanup(SQLModel, table=True):
    """Only retain the identifiers needed to locate an abandoned export."""
    __tablename__ = "pending_export_cleanup"

    id: str = Field(primary_key=True)
    book_id: str
    workspace: str
    archive_name: str


class ShotMediaBatch(SQLModel, table=True):
    __tablename__ = "shot_media_batches"
    __table_args__ = (
        Index("ix_shot_media_batch_request_id", "request_id", unique=True),
        Index("ix_shot_media_batch_book", "book_id", "created_at"),
        Index("ix_shot_media_batch_queue", "status", "queue_sequence", "created_at", "id"),
        Index("ix_shot_media_batch_active_port", "port", unique=True, sqlite_where=text(
            "status = 'images' AND paused = 0"
        )),
        Index("ix_shot_media_batch_active_book", "book_id", unique=True, sqlite_where=text(
            "status IN ('images','videos','merge_pending','merging')"
        )),
    )

    id: str = Field(primary_key=True)
    book_id: str = Field(foreign_key="shot_books.id")
    port: int = Field(foreign_key="shot_image_connections.port")
    workspace: str
    archive_name: str = Field(default="", sa_column_kwargs={"server_default": ""})
    request_id: str | None = None
    status: str = "images"
    queue_sequence: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    paused: bool = Field(default=False, sa_column_kwargs={"server_default": "0"})
    low_cpu: bool | None = None
    merge_method: str | None = None
    merge_reason: str | None = None
    items_json: str = "[]"
    narration_id: str | None = None
    voice_audio_sha256: str = Field(default="", sa_column_kwargs={"server_default": ""})
    error: str = ""
    created_at: float
    finished_at: float = 0
    merge_started_at: float = 0
    duration_ms: int | None = None
