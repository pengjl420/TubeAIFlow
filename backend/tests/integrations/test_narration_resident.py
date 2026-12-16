"""Exercise the real worker boundary with local, deterministic model doubles."""

import asyncio
import json
import runpy
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import httpx
import pytest

from app.integrations.tts import qwen3_tts_runner
from app.services import cloud_gpu

ROOT = Path(__file__).resolve().parents[3] / "scripts/cloud_narration"


@pytest.fixture
def node(monkeypatch, tmp_path):
    routes = NS(get=lambda _: lambda f: f, post=lambda _: lambda f: f)
    monkeypatch.setitem(sys.modules, "server", NS(PromptServer=NS(instance=NS(routes=routes))))
    monkeypatch.setitem(sys.modules, "aiohttp", NS(web=NS(json_response=lambda state: state)))
    monkeypatch.setitem(sys.modules, "folder_paths", NS())
    monkeypatch.setitem(sys.modules, "soundfile", NS())
    monkeypatch.setitem(sys.modules, "torch", NS(cuda=NS(is_available=lambda: True, device_count=lambda: 1)))
    monkeypatch.setenv("NARRATION_RESIDENT", "1")
    python = tmp_path / "align/bin/python"
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    runners = tmp_path / "runners"
    runners.mkdir()
    for name in ("resident.py", "align.py"):
        shutil.copy(ROOT / name, runners)
    for name in ("qwen3_tts_runner.py", "runner_io.py"):
        shutil.copy(Path(qwen3_tts_runner.__file__).with_name(name), runners)
    (runners / "torch.py").write_text("""
from types import SimpleNamespace as NS
float32, float16, bfloat16 = 1, 2, 3
cuda = NS(is_available=lambda: True, device_count=lambda: 1, is_bf16_supported=lambda: True,
          synchronize=lambda: None, empty_cache=lambda: None, OutOfMemoryError=MemoryError)
""")
    (runners / "soundfile.py").write_text("""
from pathlib import Path
from types import SimpleNamespace as NS
def write(path, samples, rate):
    Path(path).write_text(samples)
def info(path):
    return NS(duration=1)
""")
    (runners / "qwen_tts.py").write_text("""
from pathlib import Path
class Qwen3TTSModel:
    @classmethod
    def from_pretrained(cls, *args, **kwargs):
        with Path(__file__).with_name('loads').open('a') as f:
            f.write('T')
        return cls()
    def create_voice_clone_prompt(self, ref_audio, ref_text, **kwargs):
        return [Path(ref_audio).read_text() + ref_text]
    def generate_voice_clone(self, text, voice_clone_prompt, **kwargs):
        if text == 'oom':
            raise MemoryError()
        return [voice_clone_prompt[0] + text], 24000
""")
    (runners / "qwen_asr.py").write_text("""
from pathlib import Path
from types import SimpleNamespace as NS
class Qwen3ForcedAligner:
    @classmethod
    def from_pretrained(cls, *args, **kwargs):
        if Path(__file__).with_name('oom').exists():
            raise MemoryError()
        with Path(__file__).with_name('loads').open('a') as f:
            f.write('A')
        return cls()
    def align(self, audio, text, language):
        return [NS(items=[NS(text=text, start_time=0, end_time=1)])]
""")
    values = runpy.run_path(str(ROOT / "nodes.py"))
    values["run_engine"].__globals__.update(ROOT=tmp_path, ENV_ROOT=tmp_path, check_interrupt=lambda: None)
    try:
        yield NS(**values)
    finally:
        values["resident"].close()


def control(node, operation):
    return asyncio.run(node.resident_control(NS(match_info={"operation": operation})))


def speak(node, work, text):
    work.mkdir()
    (work / "voice").write_text(work.name)
    (work / "batch").write_text(json.dumps([{"segment_id": "1", "text": text, "output_path": str(work / "out")}]))
    node.run_qwen(["--batch-file", work / "batch", "--voice", work / "voice",
                   "--result-file", work / "results", "--progress-file", work / "progress",
                   "--require-gpu"], "ref-" + work.name)


def test_three_requests_share_only_weights(node, tmp_path):
    assert control(node, "load")["ready"]
    worker = node.resident.process
    assert control(node, "load")["ready"]
    for name in ("one", "two", "three"):
        work = tmp_path / name
        speak(node, work, "text-" + name)
        assert (work / "out").read_text() == name + "ref-" + name + "text-" + name
        assert json.loads((work / "progress").read_text())["completed"] == 1
        (work / "text").write_text(name)
        node.run_engine("align", ["align.py", "model", work / "out", work / "text", "English", work / "times"])
        assert json.loads((work / "times").read_text())[0]["text"] == name
    assert (tmp_path / "runners/loads").read_text() == "TA"
    with node.resident.lock:
        assert control(node, "release")["busy"]
        assert worker.poll() is None
    assert not control(node, "release")["loaded"]
    assert worker.returncode == 0
    assert not control(node, "release")["loaded"]


def test_partial_load_oom_releases_before_sequential_fallback(node, tmp_path):
    flag = tmp_path / "runners/oom"
    flag.touch()
    speak(node, tmp_path / "one", "hello")
    assert node.resident.process is None and node.resident.error == "oom"
    assert (tmp_path / "one/out").read_text() == "oneref-onehello"
    flag.unlink()
    control(node, "release")
    assert control(node, "load")["ready"]


def test_inference_oom_keeps_checkpoint_without_replay(node, tmp_path):
    with pytest.raises(subprocess.CalledProcessError):
        speak(node, tmp_path / "one", "oom")
    assert node.resident.process is None and node.resident.error == "oom"
    assert json.loads((tmp_path / "one/results").read_text())[0]["failure"] == "oom"
    assert (tmp_path / "runners/loads").read_text() == "TA"


@pytest.mark.parametrize("still_loaded", [False, True])
def test_release_requires_exit_confirmation(still_loaded):
    calls = []

    def respond(request):
        calls.append(request.method)
        return httpx.Response(200, json={"protocol": 1, "loaded": still_loaded or len(calls) == 1, "busy": False})

    with httpx.Client(base_url="http://mock", transport=httpx.MockTransport(respond)) as client:
        if still_loaded:
            with pytest.raises(cloud_gpu.InstanceBusy):
                cloud_gpu.release_resident(client)
        else:
            cloud_gpu.release_resident(client)
    assert calls == ["GET", "POST", "GET"]

def test_default_off_and_older_runner(node, tmp_path, monkeypatch):
    monkeypatch.delenv("NARRATION_RESIDENT")
    assert not control(node, "load")["enabled"]
    speak(node, tmp_path / "legacy", "hello")
    assert node.resident.process is None
    monkeypatch.setenv("NARRATION_RESIDENT", "1")
    (tmp_path / "runners/resident.py").unlink()
    assert control(node, "load")["error"] == "incompatible_runner"
    speak(node, tmp_path / "old", "hello")
    assert (tmp_path / "runners/loads").read_text() == "TT"


def test_no_silent_cpu_fallback(node, tmp_path, monkeypatch):
    monkeypatch.setattr(sys.modules["torch"].cuda, "is_available", lambda: False)
    with pytest.raises(RuntimeError, match="CUDA"):
        speak(node, tmp_path / "one", "test")
    assert node.resident.error == "cuda_required"
    assert not (tmp_path / "runners/loads").exists()


def test_status_only_exposes_protocol_fields():
    from app.services.narration.cloud_tts import _resident_status

    assert _resident_status(None) is None
    assert _resident_status({"protocol": 2}) is None
    state = _resident_status({"protocol": 1, "error": "private", "text": "private", "models": ["private"]})
    assert state["error"] == "unknown" and "private" not in json.dumps(state)


def test_unresponsive_worker_is_reaped(node):
    from unittest.mock import Mock

    worker = node.resident.process = Mock()
    worker.wait.side_effect = [subprocess.TimeoutExpired("worker", 10),
                               subprocess.TimeoutExpired("worker", 3), -9]
    node.resident.close()
    worker.terminate.assert_called_once()
    worker.kill.assert_called_once()
    assert worker.wait.call_count == 3 and node.resident.process is None
