from sqlmodel import Field, SQLModel


class CloudTTSTest(SQLModel, table=True):
    __tablename__ = "cloud_tts_tests"

    id: str = Field(primary_key=True)
    request_id: str = Field(unique=True)
    connection_port: int
    local_port: int
    voice_id: str
    voice_name: str
    engine: str
    language: str
    text: str
    reference_text: str = ""
    reference_extension: str
    speed: float = 1.0
    align: bool = False
    require_gpu: bool = True
    workspace: str
    status: str = Field(default="queued", index=True)
    prompt_id: str = ""
    output_json: str = ""
    alignment_json: str = ""
    device: str = ""
    duration: float | None = None
    error: str = ""
    created_at: float
    updated_at: float
    preparing: bool = Field(default=False, sa_column_kwargs={"server_default": "0"})
    next_check: float = 0
    missing_since: float = Field(default=0, sa_column_kwargs={"server_default": "0"})
