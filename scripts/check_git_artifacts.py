#!/usr/bin/env python3
"""Cross-platform (Windows + macOS) Git pre-commit guard against generated/media/secret artifacts."""

from __future__ import annotations

import re
import subprocess
import sys

MAX_BYTES = 10 * 1024 * 1024

FORBIDDEN_PATH = re.compile(
    r"(?i)(^(backend/workspace|workspace|runtimes?|data|models|reports|\.downloads|desktop-tauri/src-tauri/(target|gen|engine|\.engine-[^/]+))(/|$)"
    r"|(^|/)(\.venv(?:-mac)?|venv|node_modules|dist)(/|$))"
)
FORBIDDEN_NAME = re.compile(r"(?i)(^|/)\.env(?:\..+)?$")
FORBIDDEN_EXT = re.compile(
    r"(?i)\.(db|sqlite|sqlite3|safetensors|ckpt|pt|pth|onnx|wav|mp3|flac|m4a|mp4|mov|mkv|avi)$"
)


def main() -> int:
    result = subprocess.run(
        ["git", "-c", "core.quotepath=false", "diff", "--cached", "--name-only", "-z", "--diff-filter=ACMR"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    files = [path for path in result.stdout.split("\0") if path]
    errors: list[str] = []
    for path in files:
        normalized = path.replace("\\", "/")
        if (
            FORBIDDEN_PATH.search(normalized)
            or FORBIDDEN_NAME.search(normalized)
            or FORBIDDEN_EXT.search(normalized)
        ):
            errors.append(f"Forbidden generated, secret, model, or media file: {path}")
            continue
        size_proc = subprocess.run(
            ["git", "cat-file", "-s", f":{path}"],
            capture_output=True,
            text=True,
            check=False,
        )
        if size_proc.returncode == 0 and int(size_proc.stdout.strip()) > MAX_BYTES:
            errors.append(f"File exceeds {MAX_BYTES} bytes: {path} ({size_proc.stdout.strip()} bytes)")

    if errors:
        print("Commit blocked:\n" + "\n".join(errors), file=sys.stderr)
        return 1
    print(f"Git artifact check passed ({len(files)} staged files).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
