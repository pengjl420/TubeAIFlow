import json
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from app.integrations.tts import qwen3_tts_runner, runner_io


@pytest.fixture
def cuda(monkeypatch):
    gpu = NS(mem_get_info=lambda: (24 << 30, 32 << 30), memory_allocated=lambda: 1 << 30,
             max_memory_allocated=lambda: 4 << 30, reset_peak_memory_stats=lambda: None,
             is_available=lambda: True, is_bf16_supported=lambda: True, OutOfMemoryError=MemoryError,
             empty_cache=lambda: None)
    monkeypatch.setitem(sys.modules, "torch", NS(cuda=gpu, float32=1, float16=2, bfloat16=3))
    for name in ("TTS", "ALIGN"):
        monkeypatch.delenv(f"NARRATION_{name}_BATCH", raising=False)
    return gpu


def test_adaptive_retry_preserves_success(cuda):
    sizes = []

    def infer(group):
        sizes.append(len(group))
        if len(group) > 4:
            raise MemoryError()
        return group

    results = list(runner_io.inference_batches(range(12), infer, stage="TTS", gpu=True, length=int))
    assert sizes == [4, 8, 4, 4]
    assert results == [(i, i, None) for i in reversed(range(12))]


def test_alignment_isolates_errors(cuda, monkeypatch, tmp_path):
    calls = []

    def align(audio, text, language):
        calls.append(audio)
        if "bad" in audio:
            raise RuntimeError("invalid")
        return [NS(items=[NS(text=t, start_time=0, end_time=1)]) for t in text]

    monkeypatch.setitem(sys.modules, "runner_io", runner_io)
    monkeypatch.setitem(sys.modules, "qwen_asr", NS(Qwen3ForcedAligner=NS(from_pretrained=lambda *a, **k: NS(align=align))))
    monkeypatch.setitem(sys.modules, "soundfile", NS(info=lambda wav: NS(duration=int(wav) if wav.isdigit() else 1)))
    manifest, result = tmp_path / "input", tmp_path / "result"
    manifest.write_text(json.dumps([dict(id=i, wav=i, text=i) for i in ["2", "3", "bad", "301"]]))
    monkeypatch.setattr(sys, "argv", ["align", "model", "--batch", str(manifest), "English", str(result)])
    runpy.run_path(str(Path(__file__).resolve().parents[3] / "scripts/cloud_narration/align.py"), run_name="__main__")
    assert calls[0] == ["3", "2", "bad"]
    assert {k: v[0]["text"] for k, v in json.loads(result.read_text()).items()} == {"2": "2", "3": "3"}


@pytest.mark.parametrize("free,expected", [(24, [2]), (10, [2]), (9, [1, 1])])
def test_tts_batch_mapping(cuda, monkeypatch, tmp_path, free, expected):
    cuda.mem_get_info = lambda: (free << 30, 32 << 30)
    texts = {"x": "x" * 2499, "long": "y" * 2571}
    sizes = []

    def generate(text, language, voice_clone_prompt, **kwargs):
        if isinstance(text, str):
            assert language == "English"
            text = [text]
        else:
            assert text == [texts["long"], texts["x"]] and language == ["English"] * 2
        sizes.append(len(text))
        assert voice_clone_prompt == ["ref"] * len(text)
        return text, 24000

    model = NS(generate_voice_clone=generate, create_voice_clone_prompt=lambda **k: ["ref"])
    monkeypatch.setitem(sys.modules, "qwen_tts", NS(Qwen3TTSModel=NS(from_pretrained=lambda *a, **k: model)))
    monkeypatch.setitem(sys.modules, "soundfile", NS(write=lambda path, wav, rate: Path(path).write_text(wav)))
    monkeypatch.setattr(sys, "path", sys.path.copy())
    manifest = tmp_path / "input"
    manifest.write_text(json.dumps([dict(segment_id=i, text=texts[i], output_path=str(tmp_path / i)) for i in ["x", "long"]]))
    monkeypatch.setattr(sys, "argv", ["tts", "--qwen-root", str(tmp_path), "--model-dir", ".", "--require-gpu",
                                    "--voice", "ref", "--language", "English", "--batch-file", str(manifest),
                                    "--result-file", str(tmp_path / "result"), "--progress-file", str(tmp_path / "progress")])
    assert qwen3_tts_runner.main() == 0
    assert sizes == expected
    assert all((tmp_path / key).read_text() == value for key, value in texts.items())
    assert json.loads((tmp_path / "progress").read_text())["completed"] == 2


@pytest.mark.parametrize("modern,dedicated,setting,width,expected", [
    (True, True, None, 900, 20), (True, False, None, 900, 4), (True, False, "8", 900, 8),
    (True, False, "invalid", 900, 4), (False, True, None, 900, 2), (False, False, None, 10, 4),
])
def test_submit_persists_negotiated_manifest(monkeypatch, modern, dedicated, setting, width, expected):
    from app.services.narration import cloud_voice as service

    monkeypatch.delenv("NARRATION_SUBMIT_BATCH", raising=False)
    if setting:
        monkeypatch.setenv("NARRATION_SUBMIT_BATCH", setting)
    ready = dict(dedicated_gpu=dedicated, cuda_visible=True, batch=True, long_batch=modern, alignment=True)
    monkeypatch.setattr(service.cloud_tts, "readiness", lambda _: ready)
    monkeypatch.setattr(service, "_upload", lambda http, path, name: name)
    monkeypatch.setattr(service, "_wav_path", lambda task, index: index)
    monkeypatch.setattr(service.cloud_gpu, "lock_database", lambda _: None)
    task = NS(id=1, status="completed", subtitle_status="cloud_queued")
    monkeypatch.setattr(service.cloud_gpu, "phase_allowed", lambda *_: True)
    monkeypatch.setattr(service, "_queue_heads", lambda _: {task.id})
    rows = [dict(index=i, text="a" * width) for i in range(1, 21)]
    monkeypatch.setattr(service.cloud_gpu, "can_submit_locked", lambda *args, **kwargs: True)
    monkeypatch.setattr(service.cloud_gpu, "require_empty_queue", lambda _: None)
    batch = NS(port=8189, id="a" * 32, kind="alignment", items_json=json.dumps(rows))
    committed = []
    session = NS(get=lambda model, *a, **k: None if model is service.CloudGPUInstance else task,
                 commit=lambda: committed.append(json.loads(batch.items_json)))

    def submit(http, workflow, key):
        assert committed == [rows[:expected]]
        manifest = json.loads(workflow["2"]["inputs"]["manifest"])
        assert [row["index"] for row in manifest] == list(range(1, expected + 1))
        return "prompt"

    monkeypatch.setattr(service.comfyui, "submit", submit)
    service._submit(session, None, task, batch, dict(language="en-US", comfy_target=[]),
                    NS(renew=lambda *_: True, lock=lambda _: True))
    assert batch.status == "remote"


def test_bad_input_does_not_disable_batching(cuda, capsys):
    calls = []

    def infer(group):
        calls.append(len(group))
        if any(row["id"] == 8 for row in group):
            raise ValueError("private text")
        return group

    rows = [{"id": i} for i in range(1, 9)]
    result = list(runner_io.inference_batches(rows, infer, stage="ALIGN", gpu=True, length=lambda r: r["id"]))
    assert calls == [4, 2, 1, 1, 2, 4]
    assert [r["id"] for r, _, e in result if e is not None] == [8]
    log = capsys.readouterr().err
    assert "segment=8 error=ValueError" in log and "private text" not in log


@pytest.mark.parametrize("setting", ["", "0", "-2", "4.0", "invalid"])
def test_invalid_setting(cuda, monkeypatch, capsys, setting):
    monkeypatch.setenv("NARRATION_TTS_BATCH", setting)
    calls = []

    def infer(group):
        calls.append(len(group))
        return group

    list(runner_io.inference_batches([1, 2], infer, stage="TTS", gpu=True, length=int))
    assert calls == [1, 1]
    assert "Invalid NARRATION_TTS_BATCH" in capsys.readouterr().err


def test_budget_and_low_memory(cuda, monkeypatch):
    monkeypatch.setenv("NARRATION_ALIGN_BATCH", " AUTO ")
    calls = []

    def infer(group):
        calls.append(group)
        return group

    def run():
        list(runner_io.inference_batches([1, 2, 3, 4], infer, stage="ALIGN", gpu=True, length=int, budget=7))

    run()
    assert calls == [[4, 3], [2, 1]]
    calls.clear()
    cuda.mem_get_info = lambda: (1 << 30, 24 << 30)
    run()
    assert calls == [[4], [3], [2], [1]]


@pytest.mark.parametrize("phase", ["queued", "downloading"])
def test_claim_renewal_and_takeover(tmp_path, monkeypatch, phase):
    from sqlmodel import Session, create_engine
    from app.services.narration import cloud_voice as service

    engine = create_engine(f"sqlite:///{tmp_path / 'claim.sqlite'}")
    model = service.CloudVoiceBatch
    model.__table__.create(engine)
    monkeypatch.setattr(service, "time", NS(time=lambda: 200))
    with Session(engine) as first, Session(engine) as second:
        batch = model(id="a", task_id="t", port=1, kind="alignment", items_json="[]", status=phase, next_check=240)
        first.add(batch)
        first.commit()
        owner = service._BatchClaim("a", 240, phase)
        assert owner.renew(first, batch)
        other = second.get(model, "a")
        assert other.next_check == 440
        other.next_check = 700
        second.commit()
        batch.error = "stale"
        assert not owner.lock(first)
        assert batch.next_check == 700 and batch.error == ""


def test_runner_protocol(cuda, monkeypatch, tmp_path):
    routes = NS(get=lambda path: lambda func: func, post=lambda path: lambda func: func)
    monkeypatch.setitem(sys.modules, "server", NS(PromptServer=NS(instance=NS(routes=routes))))
    monkeypatch.setitem(sys.modules, "folder_paths", NS())
    monkeypatch.setitem(sys.modules, "soundfile", NS())
    monkeypatch.setitem(sys.modules, "aiohttp", NS(web=NS()))
    root = Path(__file__).resolve().parents[3] / "scripts/cloud_narration"
    check = runpy.run_path(str(root / "nodes.py"))["compatible_runner"]
    monkeypatch.setitem(check.__globals__, "ROOT", tmp_path)
    runners = tmp_path / "runners"
    runners.mkdir()
    assert not check("runner_io.py")
    (runners / "runner_io.py").write_text("BATCH_RUNNER_PROTOCOL = 1")
    assert not check("runner_io.py")
    for path in (Path(runner_io.__file__), Path(qwen3_tts_runner.__file__), root / "align.py"):
        (runners / path.name).write_bytes(path.read_bytes())
        assert check(path.name)


@pytest.mark.parametrize("api", ["mem_get_info", "memory_allocated", "reset_peak_memory_stats", "max_memory_allocated"])
def test_cuda_stats_failure_keeps_results(cuda, monkeypatch, api):
    def unavailable():
        raise RuntimeError("stats unavailable")

    monkeypatch.setattr(cuda, api, unavailable)
    sizes = []

    def infer(group):
        sizes.append(len(group))
        return group

    results = list(runner_io.inference_batches(range(7), infer, stage="TTS", gpu=True, length=int))
    assert sizes == ([4, 1, 1, 1] if api == "max_memory_allocated" else [1] * 7)
    assert results == [(i, i, None) for i in reversed(range(7))]


@pytest.mark.parametrize("setting,expected", [("3", 3), ("0", 1), ("40", 20), ("invalid", 20)])
def test_submit_limit(monkeypatch, setting, expected):
    from app.services.narration import cloud_voice

    monkeypatch.setenv("NARRATION_SUBMIT_BATCH", setting)
    assert cloud_voice._batch_limit() == expected


def test_archive_lost_claim_does_not_replace_wav(tmp_path, monkeypatch):
    from app.services.narration import cloud_voice as service

    target = tmp_path / "1.wav"
    audio = dict(type="output", subfolder="TubeAiFolwNarration", filename="a" * 32 + ".wav")
    batch = NS(kind="tts", items_json=json.dumps([dict(index=1, text="a")]),
               results_json=json.dumps([dict(index=1, audio=audio)]))
    monkeypatch.setattr(service, "_entry", lambda *_: None)
    monkeypatch.setattr(service, "_wav_path", lambda *_: target)

    def download(http, record, temporary):
        temporary.write_bytes(b"stale")
        target.write_bytes(b"new owner")
        return 1

    monkeypatch.setattr(service.cloud_tts, "download_wav", download)
    owner = NS(renew=lambda *_: True, lock=lambda *_: False)
    with pytest.raises(service._ClaimLost):
        service._archive(NS(get=lambda *_: NS(text="a")), None, NS(plan_id=1), batch, owner)
    assert target.read_bytes() == b"new owner"
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize("code,message", [("timeout", "推理超时"), ("oom", "显存不足"), ("process", "推理进程异常"),
                                          ("untrusted", "未完成")])
def test_missing_audio_reason_is_allowlisted(monkeypatch, code, message):
    from app.services.narration import cloud_voice as service

    batch = NS(kind="tts", items_json=json.dumps([dict(index=1, text="a")]),
               results_json=json.dumps([dict(index=1, failure=code)]))
    monkeypatch.setattr(service, "_entry", lambda *_: None)
    with pytest.raises(ValueError, match=message) as error:
        service._archive(NS(get=lambda *_: NS(text="a")), None, NS(plan_id=1), batch, NS(renew=lambda *_: True))
    assert code not in str(error.value)


def test_archive_keeps_valid_segments_after_invalid_wav(tmp_path, monkeypatch):
    import wave
    from app.services.narration import cloud_voice as service

    rows = [dict(index=i, text="a") for i in range(1, 5)]
    audio = dict(type="output", subfolder="TubeAiFolwNarration", filename="a" * 32 + ".wav")
    batch = NS(kind="tts", items_json=json.dumps(rows),
               results_json=json.dumps([dict(index=r["index"], audio=audio) for r in rows]))
    monkeypatch.setattr(service, "directory", lambda task: tmp_path)
    task = NS(plan_id=1, output_filename="test.wav")
    segments = {i: NS(text="a", position=i) for i in range(1, 5)}
    session = NS(get=lambda model, key: segments[key[1]], commit=lambda: None)
    owner = NS(renew=lambda *_: True, lock=lambda *_: True)
    durations = iter([1, 301, None, 2])

    def download(http, record, temporary):
        temporary.write_bytes(b"wav")
        duration = next(durations)
        if duration is None:
            raise wave.Error()
        return duration

    monkeypatch.setattr(service.cloud_tts, "download_wav", download)
    with pytest.raises(ValueError, match="第 2 段.*第 3 段"):
        service._archive(session, None, task, batch, owner)
    assert [i for i, segment in segments.items() if service._entry(task, segment)] == [1, 4]
    assert not any(service._wav_path(task, i).exists() for i in (2, 3))


@pytest.mark.parametrize("timeout", [True, False])
def test_alignment_recovers_interrupted_runner(cuda, monkeypatch, tmp_path, timeout):
    import subprocess

    root = Path(__file__).resolve().parents[3] / "scripts/cloud_narration"
    routes = NS(get=lambda path: lambda func: func, post=lambda path: lambda func: func)
    monkeypatch.setitem(sys.modules, "server", NS(PromptServer=NS(instance=NS(routes=routes))))
    monkeypatch.setitem(sys.modules, "folder_paths", NS())
    monkeypatch.setitem(sys.modules, "aiohttp", NS(web=NS()))
    monkeypatch.setitem(sys.modules, "runner_io", runner_io)
    monkeypatch.setitem(sys.modules, "soundfile", NS(info=lambda wav: NS(duration=1)))
    monkeypatch.setenv("NARRATION_ALIGN_BATCH", "1")

    def align(audio, text, language):
        if audio == "b":
            raise SystemExit(1)
        return [NS(items=[NS(text=text, start_time=0, end_time=1)])]

    monkeypatch.setitem(sys.modules, "qwen_asr", NS(Qwen3ForcedAligner=NS(from_pretrained=lambda *a, **k: NS(align=align))))
    run = runpy.run_path(str(root / "nodes.py"))["NarrationBatch"]._align

    def interrupt(engine, args, segments):
        monkeypatch.setattr(sys, "argv", list(map(str, args)))
        with pytest.raises(SystemExit):
            runpy.run_path(str(root / "align.py"), run_name="__main__")
        if timeout:
            raise subprocess.TimeoutExpired("align", 600)
        raise subprocess.CalledProcessError(1, "align")

    monkeypatch.setitem(run.__globals__, "run_engine", interrupt)
    result = run(tmp_path, [dict(id=x, wav=x, text=x) for x in "ab"], "English")
    assert result["a"][0]["text"] == "a"
    assert result["b"] == {"failure": "timeout" if timeout else "process"}


@pytest.mark.parametrize("width", [2, 3, 4])
def test_long_segments_share_inference(cuda, monkeypatch, width):
    monkeypatch.setenv("NARRATION_TTS_BATCH", str(width))
    rows = [2581, 2495, 2614, 2707][:width]
    sizes = []

    def infer(group):
        sizes.append(len(group))
        return group

    list(runner_io.inference_batches(rows, infer, stage="TTS", gpu=True, length=int, budget=12000))
    assert sizes == [width]


def test_progress_sample_is_scoped_and_expires(monkeypatch):
    from app.services.narration import cloud_voice
    monkeypatch.setattr(cloud_voice, "_samples", {})
    monkeypatch.setattr(cloud_voice, "time", NS(monotonic=lambda: 10))
    response = NS(status_code=200, json=lambda: dict(size=4, gpu=42, completed=1, text="private"))
    cloud_voice._sample_progress(NS(get=lambda *a, **kw: response), NS(id="first"))
    assert cloud_voice.live_progress("first") == dict(size=4, gpu=42, completed=1)
    assert not cloud_voice.live_progress("second")
    monkeypatch.setattr(cloud_voice.time, "monotonic", lambda: 21)
    assert not cloud_voice.live_progress("first")


def test_narration_timeout_and_live_metrics(cuda, monkeypatch, tmp_path):
    import subprocess

    routes = NS(get=lambda path: lambda func: func, post=lambda path: lambda func: func)
    monkeypatch.setitem(sys.modules, "server", NS(PromptServer=NS(instance=NS(routes=routes))))
    for module in ("folder_paths", "soundfile", "aiohttp"):
        monkeypatch.setitem(sys.modules, module, NS(web=NS()))
    root = Path(__file__).resolve().parents[3] / "scripts/cloud_narration"
    nodes = runpy.run_path(str(root / "nodes.py"))
    run = nodes["run_engine"]
    monkeypatch.setitem(run.__globals__, "ROOT", tmp_path)
    monkeypatch.setitem(run.__globals__, "ENV_ROOT", tmp_path)
    python = tmp_path / "align/bin/python"
    python.parent.mkdir(parents=True)
    python.touch()
    deadlines = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: deadlines.append(kw["timeout"]))
    run("align", ["qwen3_tts_runner.py"], segments=4)
    run("align", ["align.py"], segments=4)
    assert deadlines == [2400, 600]
    key = "a" * 32
    work = tmp_path / "tmp" / (key + "-abc")
    work.mkdir(parents=True)
    (work / "progress.json").write_text(json.dumps(dict(batch_size=4, completed=0, text="private")))
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: "37\n")
    assert nodes["batch_progress"](key) == dict(size=4, completed=0, gpu=37)
    assert nodes["batch_progress"]("*") == {}


def test_mixed_prompts_reused_across_groups_and_split_retry(cuda, tmp_path, monkeypatch):
    calls, references = [], []

    def prompt(ref_audio, **kwargs):
        references.append(Path(ref_audio).stem)
        return [references[-1]]

    def generate(text, voice_clone_prompt, **kwargs):
        calls.append((text, voice_clone_prompt))
        if len(calls) == 3:
            raise MemoryError()
        return text, 24000

    model = NS(generate_voice_clone=generate, create_voice_clone_prompt=prompt)
    monkeypatch.setitem(sys.modules, "qwen_tts", NS(Qwen3TTSModel=NS(from_pretrained=lambda *a, **k: model)))
    monkeypatch.setitem(sys.modules, "soundfile", NS(write=lambda path, wav, rate: Path(path).write_text(wav)))
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setenv("NARRATION_TTS_BATCH", "8")
    manifest = tmp_path / "input"
    (tmp_path / "second.txt").write_text("second voice")
    manifest.write_text(json.dumps([dict(segment_id=str(i), text=str(i), second=i > 9,
                                         output_path=str(tmp_path / str(i))) for i in range(1, 13)]))
    monkeypatch.setattr(sys, "argv", ["tts", "--qwen-root", str(tmp_path), "--model-dir", ".", "--require-gpu",
                                    "--voice", "first.wav", "--language", "English", "--batch-file", str(manifest),
                                    "--result-file", str(tmp_path / "result"), "--progress-file", str(tmp_path / "progress")])
    assert qwen3_tts_runner.main() == 0
    assert references == ["first", "second"]
    assert [len(text) for text, _ in calls] == [4, 4, 4, 2, 2]
    assert calls[2] == (["9", "10", "11", "12"], ["first", "second", "second", "second"])
    assert calls[3][1] == ["first", "second"] and calls[4][1] == ["second", "second"]


def test_shared_progress_is_local_to_task(monkeypatch):
    from app.services.narration import cloud_voice

    monkeypatch.setattr(cloud_voice, "_samples", {})
    data = dict(completed=8, size=4, finished_ids=list(range(1, 9)), active_ids=[9, 10, 11, 12], gpu=19)
    http = NS(get=lambda *a, **kw: NS(status_code=200, json=lambda: data))
    for name, offset, size, completed, active in [("A", 0, 9, 8, 1), ("B", 9, 3, 0, 3)]:
        items = [dict(shared=dict(key="A", offset=offset, total=12))] + [{}] * (size - 1)
        cloud_voice._sample_progress(http, NS(id=name, items_json=json.dumps(items)))
        assert cloud_voice.live_progress(name) == dict(
            completed=completed, size=active, gpu=19, shared_size=4, shared_total=12)
    data = dict(completed=8, size=4, gpu=19)
    cloud_voice._sample_progress(http, NS(id="B", items_json=json.dumps(items)))
    assert cloud_voice.live_progress("B") == dict(shared_size=4, shared_total=12, gpu=19)
