import asyncio
import os
from pathlib import Path
import subprocess
import sys
from threading import Event
from unittest.mock import Mock

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from app import main
from app.api.youtube_downloads import require_local
from app.shared import local_access
from app.shared.local_access import authenticated


def test_launcher_consumes_credentials_before_spawning_tools(tmp_path):
    script = """
import os, subprocess, sys
from app import database, run, main
from fastapi.testclient import TestClient

database.create_db_and_tables()
client = TestClient(main.app)
assert run.STARTUP_ID == client.get('/api/health').json()['data']['startup_id'] == 'startup'
assert client.get('/api/missing').status_code == 401
assert client.get('/api/missing', headers={'Authorization': 'Bearer private'}).status_code == 404
assert client.get('/api/voices/missing/audio?api_token=media').status_code == 404
for env in (None, os.environ.copy()):
    subprocess.run([sys.executable, '-c',
        "import os; assert not {'TUBE_API_TOKEN', 'TUBE_MEDIA_TOKEN', 'TUBE_STARTUP_ID'} & os.environ.keys()"
    ], env=env, check=True)
"""
    subprocess.run(
        [sys.executable, "-c", script], check=True, cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, "TUBE_DATA_ROOT": str(tmp_path), "TUBE_STARTUP_ID": "startup",
             "TUBE_API_TOKEN": "private", "TUBE_MEDIA_TOKEN": "media"},
    )


def test_invalid_token_and_origin(monkeypatch):
    monkeypatch.setattr(local_access, "_API_TOKEN", "private")
    client = TestClient(main.app)
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/settings?api_token=测试").status_code == 401
    assert client.get("/api/voices/test/audio?api_token=测试").status_code == 401
    assert client.get("/api/settings?api_token=private").status_code == 401
    assert client.get("/api/health", headers={"Origin": "https://example.org"}).status_code == 403
    response = client.get("/api/missing", headers={"Authorization": "Bearer private"})
    assert response.status_code == 404


@pytest.mark.parametrize("origin", ["http://tauri.localhost", "tauri://localhost"])
def test_desktop_media_token_and_download_origin(monkeypatch, origin):
    monkeypatch.setattr(local_access, "_API_TOKEN", "private")
    monkeypatch.setattr(local_access, "_MEDIA_TOKEN", "media")
    scope = {
        "type": "http", "method": "GET", "scheme": "http",
        "server": ("127.0.0.1", 18080), "client": ("127.0.0.1", 50000),
        "headers": [(b"origin", origin.encode())], "query_string": b"api_token=media",
        "path": "/api/tools/youtube-downloads/tasks",
    }
    require_local(Request(scope))
    assert not authenticated(Request(scope))
    for path in ("/api/tools/voice-generation/tasks/x/segments/1/audio",
                 "/api/shot-books/b/assets/a/image/hash",
                 "/api/shot-books/b/shots/s/image-jobs/job/videos/01.mp4",
                 "/api/shot-books/b/media-batches/x/video"):
        assert authenticated(Request({**scope, "path": path}))
        assert not authenticated(Request({**scope, "path": path, "method": "POST"}))


@pytest.mark.parametrize("alive", [False, True])
def test_worker_timeout_prevents_clean_shutdown(monkeypatch, alive):
    stop = Event()
    worker = Mock()
    worker.name = "merge"
    worker.is_alive.return_value = alive
    monkeypatch.setattr(main.tunnels, "stop", Mock())
    monkeypatch.setattr(main.process_runner, "cancel_local_workers", Mock())
    monkeypatch.setattr(main.youtube_download, "stop_worker", Mock())
    assert asyncio.run(main._stop_workers([(stop, worker)])) is not alive
    assert stop.is_set()
    worker.join.assert_called_once_with(timeout=8.0)


def test_clean_desktop_accepts_versioned_tools(tmp_path, monkeypatch):
    from app import config
    from app.services.settings.system_settings_service import _validate_paths

    monkeypatch.setenv("TUBE_DATA_ROOT", str(tmp_path))
    monkeypatch.setattr(config, "PROJECT_RUNTIMES_DIR", tmp_path / "runtimes")
    monkeypatch.setattr(config, "MAC", False)
    monkeypatch.setattr(config, "TTS_RUNTIME_LAYOUT", {
        name: (directory, entry, tmp_path / directory, tmp_path / directory / "python.exe")
        for name, (directory, entry, _, _) in config.TTS_RUNTIME_LAYOUT.items()
    })
    settings = config.Settings(workspace_dir=tmp_path)
    for name, (_, _, root, python) in config.TTS_RUNTIME_LAYOUT.items():
        setattr(settings, f"{name}_root", root)
        setattr(settings, f"{name}_python", python)
    settings = config._normalize_paths(settings)
    assert settings.index_tts_root is None and settings.moss_tts_python is None
    for name, filename in (("ffmpeg", "ffmpeg-7.1-full_build.exe"), ("ffprobe", "ffprobe6.exe")):
        tool = tmp_path / filename
        tool.touch()
        tool.chmod(0o755)
        setattr(settings, f"{name}_path", str(tool))
    _validate_paths(settings)
    for filename in ("unknown.exe", "ffmpeg-7.bat", "ffprobe.exe"):
        tool = tmp_path / filename
        tool.touch()
        tool.chmod(0o755)
        settings.ffmpeg_path = str(tool)
        with pytest.raises(ValueError, match="ffmpeg_path"):
            _validate_paths(settings)
