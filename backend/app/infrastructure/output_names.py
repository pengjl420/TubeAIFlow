import re
from pathlib import Path
from secrets import choice
from string import ascii_lowercase, digits


INVALID_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
    *(f"{prefix}{number}" for prefix in ("COM", "LPT") for number in "123456789¹²³"),
}
SHORT_ID_PATTERN = r"[a-z0-9]{10}"
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}


def short_id() -> str:
    return "".join(choice(ascii_lowercase + digits) for _ in range(10))


def new_record_id(session, model) -> str:
    while True:
        candidate = short_id()
        if session.get(model, candidate) is None:
            return candidate


def safe_file_stem(value: str, fallback: str, limit: int = 64) -> str:
    stem = INVALID_FILENAME.sub("_", value).strip().strip(" .")[:limit].rstrip(" .")
    if not stem or stem.split(".", 1)[0].rstrip().upper() in WINDOWS_RESERVED_NAMES:
        return fallback
    return stem


def without_video_extension(value: str) -> str:
    path = Path(value)
    return value.removesuffix(path.suffix) if path.suffix.lower() in VIDEO_EXTENSIONS else value
