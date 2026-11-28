from sqlalchemy import ForeignKeyConstraint, Index, text
from sqlmodel import Field, SQLModel

from app.shared.time import utc_now_iso


class ShotImageConnection(SQLModel, table=True):
    __tablename__ = "shot_image_connections"

    port: int = Field(primary_key=True)
    credential_id: str
    ssh_password_credential_id: str = ""
    ssh_host: str = ""
    ssh_user: str = ""
    ssh_port: int = 22
    remote_port: int = 8188


class ShotImageJob(SQLModel, table=True):
    __tablename__ = "shot_image_jobs"
    __table_args__ = (
        ForeignKeyConstraint(["book_id", "shot_id"], ["book_shots.book_id", "book_shots.shot_id"]),
        Index("ix_shot_image_job_shot", "book_id", "shot_id", "created_at"),
        Index("ix_shot_image_job_active_shot", "book_id", "shot_id", unique=True, sqlite_where=text(
            "status IN ('pending','submitting','remote','downloading','waiting_remote',"
            "'waiting_download','submission_unknown')"
        )),
        Index("ix_shot_image_job_remote_port", "port", unique=True, sqlite_where=text(
            "status IN ('submitting','remote','waiting_remote','submission_unknown')"
        )),
    )

    id: str = Field(primary_key=True)
    book_id: str
    shot_id: str
    port: int = Field(foreign_key="shot_image_connections.port")
    request_id: str = Field(unique=True)
    workflow_json: str
    workflow_sha256: str
    output_node: str
    workspace: str
    status: str = Field(default="pending", index=True)
    prompt_id: str = ""
    outputs_json: str = "[]"
    images_json: str = "[]"
    error: str = ""
    deadline: float = 0
    next_check: float = 0
    created_at: str = Field(default_factory=utc_now_iso)
