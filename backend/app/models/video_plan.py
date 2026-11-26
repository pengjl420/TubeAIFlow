from sqlalchemy import ForeignKeyConstraint
from sqlmodel import Field, SQLModel

from app.shared.time import utc_now_iso


TRANSCRIPT_PROMPT_KEY = "transcript_segmentation"
DEFAULT_TRANSCRIPT_PROMPT = """请将以下逐字稿按自然句子分段，供 TTS 逐句配音。
保留原文的措辞、标点和顺序，不增删、不改写、不翻译。每行只放一句，不添加编号、空行、标题、解释或 Markdown 代码块。遇到缩写、小数或引号内的标点时，按语义判断是否断句。
只输出分段后的逐字稿。

逐字稿：
{{逐字稿}}"""


class StandardPrompt(SQLModel, table=True):
    __tablename__ = "standard_prompts"

    key: str = Field(primary_key=True)
    title: str
    content: str
    updated_at: str = Field(default_factory=utc_now_iso)


class VideoPlan(SQLModel, table=True):
    __tablename__ = "video_plans"

    id: str = Field(primary_key=True)
    title: str
    original_transcript: str
    voice_profile_id: str
    voice_profile_name: str
    reference_audio_path: str
    tts_engine: str
    language: str
    reference_audio_text: str
    cosyvoice_speed: float
    output_filename: str
    created_at: str = Field(default_factory=utc_now_iso)


class VideoTranscriptSegment(SQLModel, table=True):
    __tablename__ = "video_transcript_segments"

    plan_id: str = Field(primary_key=True, foreign_key="video_plans.id")
    position: int = Field(primary_key=True)
    text: str
    audio_path: str | None = None
    audio_duration: float | None = None


class VideoShot(SQLModel, table=True):
    __tablename__ = "video_shots"

    plan_id: str = Field(primary_key=True, foreign_key="video_plans.id")
    position: int = Field(primary_key=True)
    visual_style: str
    original_prompt: str
    visual_description: str
    image_url: str | None = None
    video_url: str | None = None
    generation_seconds: float | None = None
    video_duration: float | None = None


class VideoShotSegment(SQLModel, table=True):
    __tablename__ = "video_shot_segments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["plan_id", "shot_position"], ["video_shots.plan_id", "video_shots.position"]
        ),
        ForeignKeyConstraint(
            ["plan_id", "segment_position"],
            ["video_transcript_segments.plan_id", "video_transcript_segments.position"],
        ),
    )

    plan_id: str = Field(primary_key=True)
    shot_position: int = Field(primary_key=True)
    segment_position: int = Field(primary_key=True)
