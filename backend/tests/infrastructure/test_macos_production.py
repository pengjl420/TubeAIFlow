import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock, patch

import pytest

from app import config
from app.infrastructure import native_dialog_service, platform_support, process_runner
from app.integrations.ssh_tunnel import Target, TunnelManager
from app.services.settings import cleanup_service, hardware_service


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS runtime layout")
def test_old_windows_paths_and_bundled_python(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PROJECT_RUNTIMES_DIR", tmp_path)
    settings = config.Settings(workspace_dir=r"D:\old", ffmpeg_path=r"C:\bin\ffmpeg.exe")
    python = tmp_path / "qwen3-tts/macos/bin/python"
    entry = tmp_path / "qwen3-tts/engine/qwen_tts/__init__.py"
    for file in (python, entry):
        file.parent.mkdir(parents=True)
        file.touch()
    python.chmod(0o755)
    result = config._normalize_paths(settings)
    assert result.qwen_tts_python == python
    assert result.index_tts_root is None and result.moss_tts_python is None
    assert result.workspace_dir == config.DEFAULT_WORKSPACE_DIR
    assert result.ffmpeg_path == "ffmpeg"


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS temp alias")
def test_system_alias_does_not_allow_nested_links(tmp_path):
    root = Path("/tmp") / tmp_path.name
    assert platform_support.canonical_system_prefix(root) == Path("/private/tmp") / tmp_path.name
    (tmp_path / "link").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError):
        cleanup_service.checked_path(tmp_path / "link" / "file", tmp_path)


def test_finder_and_cancelled_picker(tmp_path):
    file = tmp_path / '中文 "视频".mp4'
    with patch.object(platform_support, "MAC", True), patch("subprocess.run") as run:
        platform_support.reveal_file(file)
        assert run.call_args.args[0] == ["/usr/bin/open", "-R", str(file.resolve())]
        run.return_value.stdout = "\n"
        with patch.object(sys, "platform", "darwin"):
            assert native_dialog_service.select_directory(str(tmp_path), '选择 "目录"') is None
        assert run.call_args.args[0][-2:] == ['选择 "目录"', str(tmp_path.resolve())]


def test_reconnect_unresponsive_password_tunnel_after_sleep():
    manager = TunnelManager()
    target = Target("example.invalid", "test", 22, 8188)
    old = Mock()
    old.responsive.return_value = False
    manager._password_tunnels[8188] = (target, old)
    manager._clock_offsets[8188] = 0
    with patch.object(sys, "platform", "darwin"), patch.object(manager, "_authenticate"), \
            patch("app.integrations.ssh_password.PasswordTunnel") as tunnel:
        assert manager.ensure(8188, target, password="test")
        old.close.assert_called_once()
        assert not manager.ensure(8188, target, password="test")
        tunnel.assert_called_once()
        manager.stop()


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")
def test_cancel_private_group():
    with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(8)"], start_new_session=True) as child:
        process_runner._terminate_process_tree(child)
        assert child.wait(timeout=3) < 0


def test_mac_memory():
    with patch.object(sys, "platform", "darwin"), patch.object(hardware_service, "_sysctl", return_value="17179869184"):
        assert hardware_service._memory_status()["total_bytes"] == 16 * 1024**3


def test_find_tool_strips_bare_exe_suffix_on_mac():
    with patch.object(platform_support, "MAC", True), patch.object(platform_support.shutil, "which") as which:
        which.side_effect = lambda candidate: "/opt/homebrew/bin/ffmpeg" if candidate == "/opt/homebrew/bin/ffmpeg" else None
        assert platform_support.find_tool("ffmpeg.exe") == "/opt/homebrew/bin/ffmpeg"


def test_mac_gpus_does_not_cache_transient_failure():
    hardware_service._mac_gpus_cache = None
    with patch.object(hardware_service.subprocess, "check_output", side_effect=[OSError("timeout"), b'{"SPDisplaysDataType":[{"sppci_model":"Apple M3"}]}']):
        assert hardware_service._mac_gpus() == []
        gpus = hardware_service._mac_gpus()
        assert len(gpus) == 1 and gpus[0]["name"] == "Apple M3"
        # Cached hit does not call subprocess again.
        assert hardware_service._mac_gpus()[0]["name"] == "Apple M3"
    hardware_service._mac_gpus_cache = None


def test_mac_hardware_rating_is_not_recommended_without_cuda(tmp_path):
    from collections import namedtuple
    from types import SimpleNamespace

    DiskUsage = namedtuple("DiskUsage", "total used free")
    settings = SimpleNamespace(workspace_dir=tmp_path, ffmpeg_path="ffmpeg", ffprobe_path="ffprobe")
    with (
        patch.object(hardware_service, "get_settings", return_value=settings),
        patch.object(hardware_service.sys, "platform", "darwin"),
        patch.object(hardware_service, "_memory_status", return_value={"total_bytes": 32 * 1024**3}),
        patch.object(hardware_service.shutil, "disk_usage", return_value=DiskUsage(200 * 1024**3, 50 * 1024**3, 150 * 1024**3)),
        patch.object(hardware_service, "_mac_gpus", return_value=[{"name": "Apple M3", "index": 0, "vram_total_mb": None, "vram_free_mb": None, "driver_version": None}]),
        patch.object(hardware_service, "_resolve_executable", return_value="/opt/homebrew/bin/ffmpeg"),
        patch.object(hardware_service, "_hardware_encoders", return_value=["h264_videotoolbox"]),
    ):
        status = hardware_service.hardware_status(probe_video_encoders=True)
    assert status["rating"] == "compatible"
    assert status["recommended_encoder"] == "h264_videotoolbox"


def test_release_clears_clock_offset():
    manager = TunnelManager()
    target = Target("example.invalid", "test", 22, 8188)
    tunnel = Mock()
    manager._password_tunnels[8188] = (target, tunnel)
    manager._clock_offsets[8188] = 123.4
    manager.release(8188, target)
    tunnel.close.assert_called_once()
    assert 8188 not in manager._clock_offsets
    assert 8188 not in manager._password_tunnels


@pytest.mark.skipif(os.name != "posix", reason="POSIX execute bit check")
def test_youtube_tool_path_falls_back_when_bundled_not_executable(tmp_path, monkeypatch):
    from app.services import youtube_download

    bundled = tmp_path / "tools" / "youtube" / "yt-dlp"
    bundled.parent.mkdir(parents=True)
    bundled.write_text("#!/bin/sh\n")
    bundled.chmod(0o644)
    fallback = tmp_path / "homebrew" / "yt-dlp"
    fallback.parent.mkdir(parents=True)
    fallback.write_text("#!/bin/sh\n")
    fallback.chmod(0o755)
    monkeypatch.setattr(youtube_download, "DEFAULT_WORKSPACE_DIR", tmp_path)
    with patch.object(youtube_download, "find_tool", return_value=str(fallback)):
        assert youtube_download.tool_path("", "yt-dlp") == str(fallback.resolve())


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS venv symlink preservation")
def test_venv_python_symlink_is_not_dereferenced_on_mac(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PROJECT_RUNTIMES_DIR", tmp_path)
    real_python = tmp_path / "base-python"
    real_python.write_text("#!/bin/sh\n")
    real_python.chmod(0o755)
    python = tmp_path / "qwen3-tts/macos/bin/python"
    entry = tmp_path / "qwen3-tts/engine/qwen_tts/__init__.py"
    python.parent.mkdir(parents=True)
    entry.parent.mkdir(parents=True)
    entry.touch()
    python.symlink_to(real_python)
    result = config._normalize_paths(config.Settings())
    assert result.qwen_tts_python == python
    assert result.qwen_tts_python != real_python


def test_tunnel_stop_during_ensure_closes_new_tunnel():
    from app.integrations.ssh_tunnel import TunnelError

    manager = TunnelManager()
    target = Target("example.invalid", "test", 22, 8188)
    created = Mock()

    def auth_then_stop(*_args, **_kwargs):
        manager.stop()
        return Mock()

    with (
        patch.object(manager, "_authenticate", side_effect=auth_then_stop),
        patch("app.integrations.ssh_password.PasswordTunnel", return_value=created),
    ):
        with pytest.raises(TunnelError):
            manager.ensure(8188, target, password="test")
    created.close.assert_called_once()
    assert 8188 not in manager._password_tunnels


def test_mac_gpus_caches_empty_display_list():
    hardware_service._mac_gpus_cache = None
    with patch.object(hardware_service.subprocess, "check_output", return_value=b'{"SPDisplaysDataType": []}') as run:
        assert hardware_service._mac_gpus() == []
        assert hardware_service._mac_gpus() == []
        assert run.call_count == 1
    hardware_service._mac_gpus_cache = None


def test_hardware_encoders_does_not_cache_transient_error():
    from types import SimpleNamespace

    hardware_service._hardware_encoders.cache_clear()
    listing = SimpleNamespace(stdout=" V..... h264_videotoolbox", returncode=0)
    ok_probe = SimpleNamespace(stdout="", returncode=0)
    with (
        patch.object(hardware_service, "_resolve_executable", return_value="ffmpeg"),
        patch.object(hardware_service, "_executable_signature", return_value=(1, 2)),
        patch.object(hardware_service.subprocess, "run", side_effect=[OSError("timeout"), listing, ok_probe]) as run,
    ):
        assert hardware_service._hardware_encoders("ffmpeg") == []
        assert hardware_service._hardware_encoders("ffmpeg") == ["h264_videotoolbox"]
        # Subsequent call hits cache without spawning subprocesses again.
        assert hardware_service._hardware_encoders("ffmpeg") == ["h264_videotoolbox"]
        assert run.call_count == 3
    hardware_service._hardware_encoders.cache_clear()


def test_mac_dialog_rejects_concurrent_open(tmp_path):
    assert native_dialog_service._dialog_lock.acquire(blocking=False)
    try:
        with patch.object(sys, "platform", "darwin"):
            with pytest.raises(RuntimeError, match="已打开"):
                native_dialog_service.select_directory(str(tmp_path))
    finally:
        native_dialog_service._dialog_lock.release()
