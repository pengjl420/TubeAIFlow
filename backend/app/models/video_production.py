from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel

from app.shared.time import utc_now_iso


class VideoProduction(SQLModel, table=True):
    __tablename__ = "video_productions"
    __table_args__ = (
        UniqueConstraint("voice_task_id"),
        UniqueConstraint("book_id"),
        UniqueConstraint("batch_id"),
    )

    id: str = Field(primary_key=True)
    title: str
    # Keep the source IDs if a tool record is deleted, so its history stays identifiable.
    voice_task_id: str | None = None
    book_id: str | None = None
    batch_id: str | None = None
    manual_json: str = "{}"
    youtube_url: str | None = None
    published_at: str | None = None
    release_date: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)

    def association(self) -> dict:
        return {"id": self.id, "title": self.title, "book_id": self.book_id,
                "batch_id": self.batch_id, "published": self.published_at is not None}


class VideoProductionEvent(SQLModel, table=True):
    __tablename__ = "video_production_events"

    id: int | None = Field(default=None, primary_key=True)
    production_id: str = Field(foreign_key="video_productions.id", index=True)
    stage: str
    action: str
    source: str
    note: str = ""
    created_at: str = Field(default_factory=utc_now_iso)

