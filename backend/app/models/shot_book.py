from sqlalchemy import ForeignKeyConstraint, Index
from sqlmodel import Field, SQLModel

from app.services.video_resolution import DEFAULT_VIDEO_RESOLUTION
from app.shared.time import utc_now_iso


class ShotBook(SQLModel, table=True):
    __tablename__ = "shot_books"
    __table_args__ = (Index("ix_shot_books_workbook_sha256", "workbook_sha256", unique=True),)

    id: str = Field(primary_key=True)
    workbook_name: str
    workbook_sha256: str | None = None
    project_title: str
    release_date: str | None = None
    voice_task_id: str | None = Field(default=None, foreign_key="voice_generation_tasks.id", ondelete="SET NULL")
    archive_name: str = Field(default="", sa_column_kwargs={"server_default": ""})
    schema_version: str
    source_kind: str
    source_name: str
    source_sha256: str
    video_resolution: str = Field(
        default=DEFAULT_VIDEO_RESOLUTION,
        sa_column_kwargs={"server_default": DEFAULT_VIDEO_RESOLUTION},
    )
    aspect_ratio: str
    style_prompt: str
    style_negative_prompt: str
    created_at: str = Field(default_factory=utc_now_iso)


class BookRow(SQLModel):
    book_id: str = Field(primary_key=True, foreign_key="shot_books.id")


class ShotFields(SQLModel):
    visual_description: str
    image_prompt: str = ""
    negative_prompt: str = ""
    motion_prompt: str = ""
    review_note: str = ""


class BookShot(BookRow, ShotFields, table=True):
    __tablename__ = "book_shots"

    shot_id: str = Field(primary_key=True)
    shot_order: int
    start_ms: int
    end_ms: int
    duration_ms: int
    visual_source: str
    reuse_shot_id: str = ""


class BookCue(BookRow, table=True):
    __tablename__ = "book_cues"

    cue_id: str = Field(primary_key=True)
    cue_order: int
    source_label: str = ""
    start_ms: int
    end_ms: int
    text_original: str


class BookAsset(BookRow, table=True):
    __tablename__ = "book_assets"

    asset_id: str = Field(primary_key=True)
    entity_id: str
    asset_type: str
    display_name: str
    variant_key: str
    reference_mode: str
    reference_prompt: str = ""
    source_note: str = ""


class BookShotCue(BookRow, table=True):
    __tablename__ = "book_shot_cues"
    __table_args__ = (
        ForeignKeyConstraint(["book_id", "shot_id"], ["book_shots.book_id", "book_shots.shot_id"]),
        ForeignKeyConstraint(["book_id", "cue_id"], ["book_cues.book_id", "book_cues.cue_id"]),
    )

    cue_id: str = Field(primary_key=True)
    shot_id: str = Field(index=True)


class BookShotAsset(BookRow, table=True):
    __tablename__ = "book_shot_assets"
    __table_args__ = (
        ForeignKeyConstraint(["book_id", "shot_id"], ["book_shots.book_id", "book_shots.shot_id"]),
        ForeignKeyConstraint(["book_id", "asset_id"], ["book_assets.book_id", "book_assets.asset_id"]),
    )

    shot_id: str = Field(primary_key=True)
    asset_id: str = Field(primary_key=True)
    ref_order: int
    usage_note: str
    required: bool = True


class BookAssetImage(BookRow, table=True):
    __tablename__ = "book_asset_images"
    __table_args__ = (
        ForeignKeyConstraint(["book_id", "asset_id"], ["book_assets.book_id", "book_assets.asset_id"]),
    )

    asset_id: str = Field(primary_key=True)
    sha256: str
    extension: str
    workspace: str
    archive_name: str = Field(default="", sa_column_kwargs={"server_default": ""})
    approved: bool = False


class BookIssue(BookRow, table=True):
    __tablename__ = "book_issues"

    issue_order: int = Field(primary_key=True)
    severity: str
    object_id: str = Field(index=True)
    code: str
    detail: str


BOOK_TABLES = (ShotBook, BookShot, BookCue, BookAsset, BookShotCue, BookShotAsset, BookIssue)
