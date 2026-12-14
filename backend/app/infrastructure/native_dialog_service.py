import subprocess
import sys
import threading
from pathlib import Path


_dialog_lock = threading.Lock()


def select_directory(initial_path: str | None = None, title: str = "选择文件夹") -> str | None:
    """Open the operating system's folder picker for this local application."""
    if sys.platform == "darwin":
        initial = _existing_directory(initial_path) or Path.home()
        # Pass paths and labels as argv, never interpolate them into AppleScript.
        script = """on run argv
            try
                activate
                set targetFolder to POSIX file (item 2 of argv) as alias
                return POSIX path of (choose folder with prompt (item 1 of argv) default location targetFolder)
            on error number -128
                return ""
            end try
        end run"""
        if not _dialog_lock.acquire(blocking=False):
            raise RuntimeError("文件夹选择窗口已打开，请先完成或关闭当前窗口")
        try:
            result = subprocess.run(
                ["/usr/bin/osascript", "-e", script, "--", title, str(initial)],
                capture_output=True,
                text=True,
                check=True,
                timeout=300,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("文件夹选择窗口超时未响应，请重试或手动填写路径") from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError("无法打开 macOS 文件夹选择窗口，请手动填写路径") from exc
        finally:
            _dialog_lock.release()
        selected = result.stdout.rstrip("\n")
        return str(Path(selected).resolve()) if selected else None
    try:
        import tkinter as tk
        from tkinter import filedialog
    except ImportError as exc:
        raise RuntimeError("当前 Python 环境不支持系统文件夹选择窗口") from exc

    initial_directory = _existing_directory(initial_path)
    with _dialog_lock:
        root = None
        try:
            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            root.update()
            selected = filedialog.askdirectory(
                parent=root,
                title=title,
                initialdir=str(initial_directory) if initial_directory else None,
                mustexist=True,
            )
        except tk.TclError as exc:
            raise RuntimeError("系统文件夹选择窗口无法打开") from exc
        finally:
            if root is not None:
                root.destroy()

    return str(Path(selected).resolve()) if selected else None


def _existing_directory(path: str | None) -> Path | None:
    if not path:
        return None
    candidate = Path(path).expanduser().resolve()
    return candidate if candidate.is_dir() else None
