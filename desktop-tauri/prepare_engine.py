"""Build a relocatable, core-only engine from a uv-managed CPython distribution."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from media_tools import native_target, unpack

ROOT = Path(__file__).resolve().parents[1]
TAURI = ROOT / "desktop-tauri" / "src-tauri"
WINDOWS = sys.platform == "win32"


def prepare() -> None:
    if sys.version_info[:2] != (3, 12) or sys.platform not in {"win32", "darwin"}:
        raise RuntimeError("Build with uv-managed Python 3.12 on Windows or macOS")
    python = Path(subprocess.check_output(
        ["uv", "python", "find", "--managed-python", "3.12"], text=True,
    ).strip()).resolve()
    base = python.parent if WINDOWS else python.parent.parent
    destination = TAURI / "engine"
    with tempfile.TemporaryDirectory(dir=TAURI, prefix=".engine-") as scratch:
        staging = Path(scratch) / "engine"
        target = native_target()
        if target:
            unpack(target, staging / "media-tools")
        else:
            print("No bundled media tools for this architecture")
        runtime = staging / "python"
        ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "site-packages", "Scripts", "include")
        if WINDOWS:
            shutil.copytree(base, runtime, ignore=ignore)
            site = runtime / "Lib/site-packages"
        else:
            shutil.copytree(base / "lib", runtime / "lib", ignore=ignore)
            (runtime / "bin").mkdir()
            shutil.copy2(python, runtime / "bin/python3.12")
            site = runtime / "lib/python3.12/site-packages"
        executable = runtime / ("python.exe" if WINDOWS else "bin/python3.12")
        backend = staging / "backend"
        shutil.copytree(ROOT / "backend/app", backend / "app", ignore=ignore)
        template_xlsx = ROOT / "backend/TubeAiFolw_SRT_Generate_Template_v1.xlsx"
        if not template_xlsx.is_file():
            raise RuntimeError(f"Missing required storyboard template: {template_xlsx}")
        shutil.copy2(template_xlsx, backend / template_xlsx.name)
        subprocess.run([
            "uv", "pip", "install", "--python", str(executable), "--target", str(site),
            "--only-binary", ":all:", "--link-mode", "copy", "-r", str(ROOT / "backend/requirements-core.txt"),
        ], check=True)
        # Smoke-test the copied interpreter and imports without touching user data.
        subprocess.run([
            str(executable), "-EsB", "-c",
            "from app.main import app; from app.database import create_db_and_tables; create_db_and_tables()",
        ], cwd=backend, env={**os.environ, "TUBE_DATA_ROOT": str(Path(scratch) / "test")}, check=True)
        if destination.exists():
            if not (destination / ".generated").is_file() and list(destination.iterdir()) != [destination / ".placeholder"]:
                raise RuntimeError(f"Refusing to replace unmanaged directory {destination}")
            destination.rename(Path(scratch) / "old")
        (staging / ".generated").touch()
        staging.rename(destination)


if __name__ == "__main__":
    prepare()
