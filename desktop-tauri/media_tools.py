"""Fetch pinned media utilities or unpack a verified offline cache into an engine."""
import gzip
import hashlib
import json
import subprocess
from pathlib import Path
import platform
import shutil
import sys
import tempfile
import urllib.request
import zipfile

HERE = Path(__file__).resolve().parent
STORE = HERE / "media-tools"
ASSETS = json.loads((HERE / "media-tools.json").read_text())
TARGETS = {
    "macos-arm64": ("darwin-arm64", "aarch64-apple-darwin", "yt-dlp_macos", ""),
    "windows-x64": ("win32-x64", "x86_64-pc-windows-msvc", "yt-dlp.exe", ".exe"),
}


def asset(name, download):
    url, size, digest = ASSETS[name]
    path = STORE / "cache" / name
    if not path.exists() and download:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as folder:
            temp = Path(folder) / name
            with urllib.request.urlopen(url, timeout=120) as source, temp.open("wb") as dest:
                shutil.copyfileobj(source, dest)
            verify(temp, size, digest)
            temp.replace(path)
    if not path.exists():
        raise RuntimeError(f"Missing {name}. Run desktop-tauri/media_tools.py first")
    verify(path, size, digest)
    return path


def verify(path, size, digest):
    if path.stat().st_size != size or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError(f"SHA-256 verification failed for {path}")


def unpack(target, directory, download=False):
    ff, deno, youtube, suffix = TARGETS[target]
    directory.mkdir(parents=True, exist_ok=True)
    for name in ("ffmpeg", "ffprobe"):
        with gzip.open(asset(f"{name}-{ff}.gz", download)) as src, (directory / (name + suffix)).open("wb") as dst:
            shutil.copyfileobj(src, dst)
    for ext in ("LICENSE", "README"):
        shutil.copyfile(asset(f"{ff}.{ext}", download), directory / f"FFmpeg.{ext}")
    with zipfile.ZipFile(asset(f"deno-{deno}.zip", download)) as archive:
        archive.extract("deno" + suffix, directory)
    shutil.copyfile(asset(youtube, download), directory / ("yt-dlp" + suffix))
    for name in ("ffmpeg", "ffprobe", "deno", "yt-dlp"):
        path = directory / (name + suffix)
        path.chmod(0o755)
        if target == native_target():
            subprocess_args = [str(path), "-version" if name.startswith("ff") else "--version"]
            subprocess.run(subprocess_args, stdout=subprocess.DEVNULL, check=True, timeout=60)


def native_target():
    return {("darwin", "arm64"): "macos-arm64", ("win32", "amd64"): "windows-x64"}.get(
        (sys.platform, platform.machine().lower())
    )


if __name__ == "__main__":
    for target in TARGETS:
        unpack(target, STORE / target, download=True)
