from sqlalchemy import Index, text
from sqlmodel import Field, SQLModel


class CloudVoiceBatch(SQLModel, table=True):
    __tablename__ = "cloud_voice_batches"
    __table_args__ = (
        Index("ix_cloud_voice_batch_due", "status", "next_check"),
        Index("uq_cloud_voice_batch_active_task", "task_id", unique=True, sqlite_where=text(
            "status IN ('queued','submitting','submission_unknown','remote','downloading')"
        )),
    )

    id: str = Field(primary_key=True)
    task_id: str = Field(foreign_key="voice_generation_tasks.id", ondelete="CASCADE", index=True)
    port: int = Field(foreign_key="shot_image_connections.port", index=True)
    kind: str
    items_json: str
    status: str = "queued"
    prompt_id: str = ""
    results_json: str = ""
    preparing: bool = Field(default=False, sa_column_kwargs={"server_default": "0"})
    next_check: float = 0
    missing_since: float = 0
    error: str = ""
