from uuid import uuid4

from sqlmodel import Field, SQLModel

from app.shared.time import utc_now_iso


class YouTubeDownloadTask(SQLModel, table=True):
    __tablename__ = "youtube_download_tasks"

    id: str = Field(default_factory=lambda: uuid4().hex[:10], primary_key=True)
    video_id: str
    quality: int
    workspace: str
    status: str = Field(default="queued", index=True)
    staging_generation: int = 0
    stage: str | None = None
    progress: float | None = None
    title: str | None = None
    width: int | None = None
    height: int | None = None
    error: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)
    started_at: str | None = None
    finished_at: str | None = None
    output_filename: str | None = None
    published_filename: str | None = None
