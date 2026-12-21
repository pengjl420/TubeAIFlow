from sqlalchemy import Column, Integer
from sqlmodel import Field, SQLModel

from app.shared.time import utc_now_iso


TRANSCRIPT_PROMPT_KEY = "transcript_segmentation"
DEFAULT_TRANSCRIPT_PROMPT = """请将以下逐字稿按自然句子分段，供 TTS 逐句配音。
保留原文的措辞、标点和顺序，不增删、不改写、不翻译。每行只放一句，不添加编号、空行、标题、解释或 Markdown 代码块。遇到缩写、小数或引号内的标点时，按语义判断是否断句。
只输出分段后的逐字稿。

逐字稿：
{{逐字稿}}"""


class StandardPromptCategory(SQLModel, table=True):
    __tablename__ = "standard_prompt_categories"

    id: str = Field(primary_key=True)
    name: str
    position: int


class StandardPrompt(SQLModel, table=True):
    __tablename__ = "standard_prompts"

    key: str = Field(primary_key=True)
    title: str
    content: str
    usage_notes: str = Field(default="", sa_column_kwargs={"server_default": ""})
    updated_at: str = Field(default_factory=utc_now_iso)
    category_id: str | None = Field(default=None, foreign_key="standard_prompt_categories.id", index=True)
    position: int = Field(default=0, sa_column=Column(Integer, nullable=False, server_default="0"))


class VideoPlan(SQLModel, table=True):
    __tablename__ = "video_plans"

    id: str = Field(primary_key=True)
    title: str
    original_transcript: str
    channel_id: str | None = Field(default=None, foreign_key="channels.id", ondelete="SET NULL")
    voice_profile_id: str = Field(index=True)
    voice_profile_name: str
    reference_audio_path: str
    tts_engine: str
    language: str
    reference_audio_text: str
    cosyvoice_speed: float
    output_filename: str
    enforce_segment_limits: bool = False
    created_at: str = Field(default_factory=utc_now_iso)


class VoiceSegmentCount(SQLModel, table=True):
    __tablename__ = "voice_segment_counts"

    plan_id: str = Field(primary_key=True, foreign_key="video_plans.id", ondelete="CASCADE")
    total: int
    done: int


class VideoTranscriptSegment(SQLModel, table=True):
    __tablename__ = "video_transcript_segments"

    plan_id: str = Field(primary_key=True, foreign_key="video_plans.id")
    position: int = Field(primary_key=True)
    text: str
    audio_path: str | None = None
    audio_duration: float | None = None
