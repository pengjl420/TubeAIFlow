import json
import os

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator
from sqlalchemy.exc import OperationalError

from app.infrastructure.platform_support import MAC, foreign_path


BASE_DIR = Path(__file__).resolve().parents[1]
DEFAULT_STORYBOARD_TEMPLATE_PATH = BASE_DIR / "TubeAiFolw_SRT_Generate_Template_v1.xlsx"
DEFAULT_DEEPSEEK_PRO_MODEL = "deepseek-v4-pro"
DEFAULT_DEEPSEEK_FLASH_MODEL = "deepseek-flash"
# Desktop installs keep the engine read-only and store user files outside the bundle.
DATA_ROOT = Path(os.environ.get("TUBE_DATA_ROOT") or BASE_DIR.parent).expanduser().resolve()
PROJECT_MODELS_DIR = DATA_ROOT / "models"
PROJECT_RUNTIMES_DIR = DATA_ROOT / "runtimes"
TTS_RUNTIME_LAYOUT = {
    "qwen_tts": (
        "qwen3-tts",
        "qwen_tts/__init__.py",
        Path(r"D:\Qwen3-TTS"),
        BASE_DIR / ".venv/Scripts/python.exe",
    ),
    "cosyvoice": (
        "cosyvoice",
        "cosyvoice/cli/cosyvoice.py",
        Path(r"D:\CosyVoice"),
        Path(r"D:\CosyVoice\.venv\Scripts\python.exe"),
    ),
    "index_tts": (
        "index-tts",
        "indextts/infer.py",
        Path(r"D:\index-tts"),
        Path(r"D:\index-tts\python310\python.exe"),
    ),
    "moss_tts": (
        "moss-tts",
        "moss_tts_local_v1.5/streaming.py",
        Path(r"D:\MOSS-TTS"),
        Path(r"D:\MOSS-TTS\.venv\Scripts\python.exe"),
    ),
}
TTS_MODEL_PATHS = {
    "index_tts_model_dir": PROJECT_MODELS_DIR / "IndexTTS",
    "moss_tts_model_dir": PROJECT_MODELS_DIR / "MOSS-TTS-Local-Transformer-v1.5",
    "moss_tts_codec_dir": PROJECT_MODELS_DIR / "MOSS-Audio-Tokenizer-v2",
    "cosyvoice_model_dir": PROJECT_MODELS_DIR / "Cosyvoice2-Yue-ZoengJyutGaai",
    "qwen_tts_model_dir": PROJECT_MODELS_DIR / "Qwen3-TTS-12Hz-1.7B-Base",
}
DEFAULT_WORKSPACE_DIR = (
    DATA_ROOT / "workspace" if os.environ.get("TUBE_DATA_ROOT") else BASE_DIR / "workspace"
).resolve()
DATABASE_PATH = DEFAULT_WORKSPACE_DIR / "app.db"
_SETTINGS_OVERRIDE: ContextVar[dict | None] = ContextVar(
    "tubeaifolw_settings_override", default=None
)

STORYBOARD_TRANSITION_NAMES = (
    "fade",
    "dissolve",
    "fadeblack",
    "smoothleft",
    "smoothright",
)


class StoryboardTransitionEffect(BaseModel):
    name: Literal["fade", "dissolve", "fadeblack", "smoothleft", "smoothright"]
    enabled: bool = True
    percentage: int = Field(ge=0, le=100)


def default_storyboard_transition_effects() -> list[StoryboardTransitionEffect]:
    return [
        StoryboardTransitionEffect(name="fade", percentage=45),
        StoryboardTransitionEffect(name="dissolve", percentage=25),
        StoryboardTransitionEffect(name="fadeblack", percentage=10),
        StoryboardTransitionEffect(name="smoothleft", percentage=10),
        StoryboardTransitionEffect(name="smoothright", percentage=10),
    ]


# Kept as an import-compatible alias for extensions written against older builds.
LandscapeTransitionEffect = StoryboardTransitionEffect


class Settings(BaseModel):
    app_host: str = "127.0.0.1"
    app_port: int = Field(default=18080, ge=1, le=65535)
    workspace_dir: Path = DEFAULT_WORKSPACE_DIR
    cleanup_enabled: bool = False
    cleanup_retention_days: int = Field(default=30, ge=1, le=3650)
    cleanup_daily_time: str = Field(default="03:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    cleanup_completed_voice_tasks: bool = False
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    yt_dlp_path: str = ""
    youtube_firefox_session: bool = False
    youtube_deno_path: str = ""
    premiere_pro_path: Path | None = None
    storyboard_transition_effects: list[StoryboardTransitionEffect] = Field(
        default_factory=default_storyboard_transition_effects
    )
    storyboard_transition_group_min_clips: int = Field(default=2, ge=2, le=20)
    storyboard_transition_group_max_clips: int = Field(default=5, ge=2, le=20)
    storyboard_transition_min_per_group: int = Field(default=1, ge=0, le=10)
    storyboard_transition_max_per_group: int = Field(default=2, ge=0, le=10)
    storyboard_transition_duration_seconds: float = Field(default=0.45, ge=0.2, le=2.0)
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-v4-flash"
    deepseek_pro_model: str = DEFAULT_DEEPSEEK_PRO_MODEL
    deepseek_flash_model: str = DEFAULT_DEEPSEEK_FLASH_MODEL
    deepseek_timeout_seconds: float = Field(default=240.0, gt=0, le=600)
    deepseek_max_tokens: int = Field(default=16384, ge=1, le=65536)
    deepseek_retry_count: int = Field(default=2, ge=0, le=10)
    storyboard_llm_cache_enabled: bool = True
    local_ai_cli_provider: Literal["codex", "antigravity"] = "codex"
    codex_cli_path: str = "codex"
    codex_cli_model: str = ""
    codex_cli_timeout_seconds: int = Field(default=900, ge=60, le=3600)
    antigravity_cli_path: str = "agy"
    antigravity_cli_args_template: str = ""
    image_generation_candidates_per_scene: int = Field(default=2, ge=1, le=4)
    image_generation_negative_prompt: str = (
        "text, watermark, logo, caption, signature, deformed anatomy, extra fingers, "
        "duplicate people, low resolution, blurry, oversaturated"
    )
    image_generation_provider_id: Literal[
        "image.seedream_5_flash"
    ] = "image.seedream_5_flash"
    seedream_api_key: str = ""
    qwen_tts_root: Path | None = None
    qwen_tts_python: Path | None = None
    qwen_tts_model_dir: Path | None = TTS_MODEL_PATHS["qwen_tts_model_dir"]
    qwen_tts_device: str = "cuda:0"
    qwen_tts_dtype: str = "bfloat16"
    qwen_tts_language: str = "Chinese"
    qwen_tts_max_new_tokens: int = Field(default=4096, ge=128, le=16384)
    cosyvoice_root: Path | None = None
    cosyvoice_python: Path | None = None
    cosyvoice_model_dir: Path | None = TTS_MODEL_PATHS["cosyvoice_model_dir"]
    cosyvoice_fp16: bool = True
    cosyvoice_instruction: str = "You are a helpful assistant."
    cosyvoice_max_attempts: int = Field(default=5, ge=1, le=5)
    cosyvoice_min_chars_per_second: float = Field(default=2.8, gt=0, le=10)
    cosyvoice_duration_slack_seconds: float = Field(default=3.0, ge=0, le=10)
    cosyvoice_duration_outlier_ratio: float = Field(default=1.45, gt=1, le=3)
    index_tts_root: Path | None = Path(r"D:\index-tts")
    index_tts_python: Path | None = Path(r"D:\index-tts\python310\python.exe")
    index_tts_model_dir: Path | None = TTS_MODEL_PATHS["index_tts_model_dir"]
    index_tts_device: str = "cuda:0"
    index_tts_max_text_tokens_per_sentence: int = Field(default=120, ge=20, le=400)
    moss_tts_root: Path | None = Path(r"D:\MOSS-TTS")
    moss_tts_python: Path | None = Path(r"D:\MOSS-TTS\.venv\Scripts\python.exe")
    moss_tts_model_dir: Path | None = TTS_MODEL_PATHS["moss_tts_model_dir"]
    moss_tts_codec_dir: Path | None = TTS_MODEL_PATHS["moss_tts_codec_dir"]
    moss_tts_device: str = "cuda:0"
    moss_tts_dtype: str = "bfloat16"
    moss_tts_max_new_tokens: int = Field(default=7500, ge=128, le=12000)
    subtitle_max_display_units: int = Field(default=22, ge=8, le=80)
    subtitle_min_cue_duration_ms: int = Field(default=1000, ge=300, le=5000)
    subtitle_max_cue_duration_ms: int = Field(default=6000, ge=1000, le=15000)
    subtitle_target_characters_per_second: float = Field(default=7.0, ge=1, le=20)

    @field_validator("app_host", mode="before")
    @classmethod
    def force_loopback_host(cls, value):
        host = str(value or "").strip().lower()
        return host if host in {"127.0.0.1", "localhost"} else "127.0.0.1"

    @field_validator(
        "qwen_tts_root",
        "qwen_tts_python",
        "qwen_tts_model_dir",
        "cosyvoice_root",
        "cosyvoice_python",
        "cosyvoice_model_dir",
        "index_tts_root",
        "index_tts_python",
        "index_tts_model_dir",
        "moss_tts_root",
        "moss_tts_python",
        "moss_tts_model_dir",
        "moss_tts_codec_dir",
        "premiere_pro_path",
        mode="before",
    )
    @classmethod
    def empty_path_is_none(cls, value):
        return None if value is None or str(value).strip() == "" else value

    @field_validator("deepseek_base_url", mode="before")
    @classmethod
    def validate_deepseek_base_url(cls, value):
        url = str(value or "").strip().rstrip("/")
        if not url:
            return "https://api.deepseek.com"
        if not url.startswith(("https://", "http://")):
            raise ValueError("DeepSeek API 地址必须以 https:// 或 http:// 开头")
        return url

    @field_validator("deepseek_pro_model", mode="before")
    @classmethod
    def validate_deepseek_pro_model(cls, value):
        model = str(value or "").strip()
        if not model or model == "DeepSeek-V4-Pro-0813":
            return DEFAULT_DEEPSEEK_PRO_MODEL
        return model

    @field_validator("deepseek_flash_model", mode="before")
    @classmethod
    def validate_deepseek_flash_model(cls, value):
        model = str(value or "").strip()
        if not model or model in {"DeepSeek-V4.1-Flash-1214", "deepseek-v4-flash"}:
            return DEFAULT_DEEPSEEK_FLASH_MODEL
        return model

    @field_validator("deepseek_model", mode="before")
    @classmethod
    def validate_deepseek_model(cls, value):
        model = str(value or "").strip()
        if model in {"deepseek-chat", "deepseek-reasoner", ""}:
            return "deepseek-v4-flash"
        if model not in {"deepseek-v4-flash", "deepseek-v4-pro"}:
            raise ValueError("Unsupported DeepSeek model")
        return model

    @field_validator("qwen_tts_dtype")
    @classmethod
    def validate_qwen_tts_dtype(cls, value):
        dtype = str(value or "").strip().lower()
        if dtype not in {"bfloat16", "float16", "float32"}:
            raise ValueError("Unsupported Qwen3-TTS dtype")
        return dtype

    @field_validator("moss_tts_dtype")
    @classmethod
    def validate_moss_tts_dtype(cls, value):
        dtype = str(value or "").strip().lower()
        if dtype not in {"bfloat16", "float16", "float32"}:
            raise ValueError("Unsupported MOSS-TTS dtype")
        return dtype

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_deepseek_defaults(cls, value):
        if not isinstance(value, dict):
            return value
        data = dict(value)
        try:
            legacy_timeout = float(data.get("deepseek_timeout_seconds")) == 60.0
        except (TypeError, ValueError):
            legacy_timeout = False
        if (
            legacy_timeout
            and data.get("deepseek_max_tokens") == 8192
            and data.get("deepseek_retry_count") == 1
        ):
            data["deepseek_timeout_seconds"] = 240.0
            data["deepseek_max_tokens"] = 16384
            data["deepseek_retry_count"] = 2
        return data

    @model_validator(mode="before")
    @classmethod
    def migrate_landscape_transition_settings(cls, value):
        if isinstance(value, dict):
            data = dict(value)
            if (
                "storyboard_transition_effects" not in data
                and "landscape_transition_effects" in data
            ):
                data["storyboard_transition_effects"] = data["landscape_transition_effects"]
            return data
        return value

    @field_validator("storyboard_transition_effects")
    @classmethod
    def validate_storyboard_transition_effects(cls, value):
        names = [item.name for item in value]
        if len(names) != len(set(names)) or set(names) != set(STORYBOARD_TRANSITION_NAMES):
            raise ValueError(
                "Storyboard transition settings must contain each supported effect once"
            )
        enabled = [item for item in value if item.enabled]
        if enabled and any(item.percentage <= 0 for item in enabled):
            raise ValueError("Enabled storyboard transitions must have a positive percentage")
        if enabled and sum(item.percentage for item in enabled) != 100:
            raise ValueError("Enabled storyboard transition percentages must total 100")
        by_name = {item.name: item for item in value}
        return [by_name[name] for name in STORYBOARD_TRANSITION_NAMES]

    @model_validator(mode="after")
    def validate_storyboard_transition_ranges(self):
        if self.storyboard_transition_group_min_clips > self.storyboard_transition_group_max_clips:
            raise ValueError("Minimum clips per transition group cannot exceed maximum clips")
        if self.storyboard_transition_min_per_group > self.storyboard_transition_max_per_group:
            raise ValueError("Minimum transitions per group cannot exceed maximum transitions")
        if self.subtitle_min_cue_duration_ms >= self.subtitle_max_cue_duration_ms:
            raise ValueError("Minimum subtitle cue duration must be shorter than maximum duration")
        return self

    @field_validator("qwen_tts_device", "qwen_tts_language", "index_tts_device", "moss_tts_device")
    @classmethod
    def non_empty_qwen_setting(cls, value):
        text = str(value or "").strip()
        if not text:
            raise ValueError("Qwen3-TTS device and language cannot be empty")
        return text

    @field_validator("image_generation_negative_prompt")
    @classmethod
    def non_empty_image_generation_setting(cls, value):
        text = str(value or "").strip()
        if not text:
            raise ValueError("Image generation negative prompt cannot be empty")
        return text

    @field_validator("image_generation_provider_id", mode="before")
    @classmethod
    def migrate_legacy_local_image_provider(cls, value):
        if str(value or "").strip() in {"image.local_sdxl", "image.seedream_5"}:
            return "image.seedream_5_flash"
        return value

    @property
    def database_url(self) -> str:
        return f"sqlite:///{DATABASE_PATH}"


def _normalize_paths(settings: Settings) -> Settings:
    if MAC:
        if foreign_path(settings.workspace_dir):
            settings.workspace_dir = DEFAULT_WORKSPACE_DIR
        for tool in ("ffmpeg", "ffprobe"):
            if foreign_path(getattr(settings, f"{tool}_path")):
                setattr(settings, f"{tool}_path", tool)
        if settings.premiere_pro_path and foreign_path(settings.premiere_pro_path):
            settings.premiere_pro_path = None
        for field in ("yt_dlp_path", "youtube_deno_path"):
            if foreign_path(getattr(settings, field)):
                setattr(settings, field, "")
    workspace = settings.workspace_dir.expanduser()
    settings.workspace_dir = (
        (BASE_DIR / workspace).resolve() if not workspace.is_absolute() else workspace.resolve()
    )
    for engine, (directory, entrypoint, legacy_root, legacy_python) in TTS_RUNTIME_LAYOUT.items():
        root_field = f"{engine}_root"
        python_field = f"{engine}_python"
        legacy_pair = (getattr(settings, root_field), getattr(settings, python_field)) == (legacy_root, legacy_python)
        if legacy_pair and (MAC or (os.environ.get("TUBE_DATA_ROOT") and
                                    not (legacy_root.is_dir() and legacy_python.is_file()))):
            setattr(settings, root_field, None)
            setattr(settings, python_field, None)
        if MAC:
            for field in (root_field, python_field):
                value = getattr(settings, field)
                if value and foreign_path(value):
                    setattr(settings, field, None)
        configured = (getattr(settings, root_field), getattr(settings, python_field))
        # Adopt the bundled pair once both files are present and preserve explicit custom installs.
        if configured not in ((None, None), (legacy_root, legacy_python)):
            continue
        runtime = PROJECT_RUNTIMES_DIR / directory
        root = runtime / "engine"
        python = runtime / "python" / "python.exe"
        if MAC:
            python = runtime / "macos" / "bin" / "python"
        if (root / entrypoint).is_file() and python.is_file() and (not MAC or os.access(python, os.X_OK)):
            setattr(settings, root_field, root)
            setattr(settings, python_field, python)
    for field_name in (
        "qwen_tts_root",
        "qwen_tts_model_dir",
        "cosyvoice_root",
        "cosyvoice_model_dir",
        "index_tts_root",
        "index_tts_model_dir",
        "moss_tts_root",
        "moss_tts_model_dir",
        "moss_tts_codec_dir",
    ):
        value = getattr(settings, field_name)
        if value is not None:
            setattr(settings, field_name, value.expanduser().resolve())
    for field_name in (
        "qwen_tts_python",
        "cosyvoice_python",
        "index_tts_python",
        "moss_tts_python",
    ):
        value = getattr(settings, field_name)
        if value is not None:
            # Keep POSIX venv python symlinks intact so Python locates pyvenv.cfg.
            expanded = value.expanduser()
            normalized = Path(os.path.abspath(expanded)) if os.name == "posix" else expanded.resolve()
            setattr(settings, field_name, normalized)
    return settings


def _ensure_workspace(settings: Settings) -> None:
    settings.workspace_dir.mkdir(parents=True, exist_ok=True)
    for name in ("projects", "voices", "voice_generations", "templates"):
        (settings.workspace_dir / name).mkdir(parents=True, exist_ok=True)


@lru_cache
def _get_live_settings() -> Settings:
    settings = Settings()
    try:
        from sqlmodel import Session

        from app.database import engine
        from app.models.settings import SystemSetting

        with Session(engine) as session:
            record = session.get(SystemSetting, 1)
            if record:
                data = json.loads(record.config_json)
                if isinstance(data, dict):
                    credential_refs = data.pop("credential_refs", {})
                    if isinstance(credential_refs, dict):
                        from app.infrastructure.credential_store import load_secret

                        for field_name, credential_id in credential_refs.items():
                            if field_name in Settings.model_fields and isinstance(
                                credential_id, str
                            ):
                                data[field_name] = load_secret(credential_id)
                    # Saved paths from older installations must not redirect TTS weights.
                    settings = Settings.model_validate({**data, **TTS_MODEL_PATHS})
    except (ImportError, json.JSONDecodeError, OperationalError, ValidationError):
        # Defaults allow database initialization before the settings table exists.
        settings = Settings()
    settings = _normalize_paths(settings)
    _ensure_workspace(settings)
    return settings


def get_settings() -> Settings:
    """Return live settings with an optional task-scoped reproducibility snapshot.

    Secrets are deliberately absent from persisted task snapshots.  They are
    resolved from the current secure credential store and merged into the
    captured non-secret settings only while a task is running.
    """
    live = _get_live_settings()
    override = _SETTINGS_OVERRIDE.get()
    if not override:
        return live
    data = live.model_dump(mode="python")
    data.update(override)
    data.update(TTS_MODEL_PATHS)
    for field_name in data:
        if field_name.lower().endswith(("_api_key", "_token", "_secret", "_password")):
            data[field_name] = getattr(live, field_name, data[field_name])
    return _normalize_paths(Settings.model_validate(data))


@contextmanager
def use_settings_snapshot(values: dict | None) -> Iterator[None]:
    token = _SETTINGS_OVERRIDE.set(dict(values) if values else None)
    try:
        yield
    finally:
        _SETTINGS_OVERRIDE.reset(token)


def clear_settings_cache() -> None:
    _get_live_settings.cache_clear()
