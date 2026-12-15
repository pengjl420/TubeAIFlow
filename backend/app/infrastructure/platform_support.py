"""Host integration only. Remote workers have their own device requirements."""
import os
import shutil
import subprocess
import sys
from pathlib import Path, PureWindowsPath

MAC = sys.platform == "darwin"


def foreign_path(value: str | Path) -> bool:
    return MAC and bool(PureWindowsPath(value).drive)


def packaged_tool(value: str) -> str | None:
    name = value.lower().removesuffix(".exe")
    if name not in {"ffmpeg", "ffprobe", "deno", "yt-dlp"}:
        return None
    directory = Path(__file__).resolve().parents[3] / "media-tools"
    return shutil.which(str(directory / (name + ".exe" if os.name == "nt" else name)))


def find_tool(value: str) -> str | None:
    packaged = packaged_tool(value)
    if packaged:
        return packaged
    if not MAC:
        return shutil.which(value)
    path = Path(value).expanduser()
    if foreign_path(value):
        name = PureWindowsPath(value).stem.lower()
        if name not in {"ffmpeg", "ffprobe"}:
            return None
    elif path.is_absolute() or "/" in value:
        return shutil.which(str(path))
    else:
        name = value[:-4] if value.lower().endswith(".exe") else value
    from app.config import DEFAULT_WORKSPACE_DIR

    if name in {"ffmpeg", "ffprobe"}:
        bundled = DEFAULT_WORKSPACE_DIR / "tools" / "ffmpeg" / "bin" / name
        if shutil.which(str(bundled)):
            return str(bundled)
    for directory in (Path("/opt/homebrew/bin"), Path("/usr/local/bin")):
        found = shutil.which(str(directory / name))
        if found:
            return found
    return shutil.which(name)


def reveal_file(path: Path) -> None:
    if MAC:
        try:
            subprocess.run(["/usr/bin/open", "-R", str(path.resolve())], check=True, timeout=8)
        except subprocess.SubprocessError as exc:
            raise OSError("Finder 无法定位文件") from exc
    elif os.name == "nt":
        resolved = path.resolve()
        try:
            subprocess.Popen(
                ["explorer.exe", f"/select,{resolved}"],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError:
            os.startfile(str(resolved.parent))
    else:
        raise NotImplementedError


def canonical_system_prefix(path: Path) -> Path:
    """Expand only macOS system aliases. Never resolve user-controlled links."""
    if MAC and path.parts[:2] in (("/", "var"), ("/", "tmp")):
        prefix = Path("/", path.parts[1])
        if prefix.resolve() == Path("/private") / prefix.name:
            return Path("/private", *path.parts[1:])
    return path
