import io
import json
import wave
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import event
from app import database
from sqlmodel import Session, SQLModel, create_engine, select

from app.api import video_plans, voice_generation
from app.integrations import comfyui
from app.models.shot_image import ShotImageConnection
from app.models.cloud_voice_batch import CloudVoiceBatch
from app.models.narration import VoiceProfile
from app.models.video_plan import VideoTranscriptSegment
from app.models.voice_generation import VoiceGenerationTask
from app.services import cloud_gpu
from app.services.narration import cloud_voice, voice_generation_queue
from app.shared.time import seconds_to_srt_time


@pytest.mark.parametrize("state", ["running", "pending", None])
def test_pause_targets_only_original_prompt(monkeypatch, state):
    calls = []
    batch = CloudVoiceBatch(id="a" * 32, task_id="voice", port=8189, kind="tts",
                            items_json="[{}]", status="remote", prompt_id="original")
    def respond(request):
        if request.url.path == "/queue":
            return httpx.Response(200, json={
                "queue_running": [[1, "original" if state == "running" else "other"]],
                "queue_pending": [[2, "original"]] if state == "pending" else []})
        calls.append(request.url.path)
        return httpx.Response(200, json={"cancelled": True})

    monkeypatch.setattr(cloud_voice.ssh_tunnel.tunnels, "stop_narration_runner",
                        lambda port, key: calls.append((port, key)))
    with httpx.Client(base_url="http://localhost:18191", transport=httpx.MockTransport(respond)) as http:
        cloud_voice._pause_remote(None, http, batch)
    expected = ["/api/jobs/original/cancel"] if state else []
    if state == "running":
        expected.append((18191, batch.id))
    assert calls == expected
    assert batch.status == "remote"


@pytest.mark.parametrize("segment_seconds", [100, 150, 300])
def test_long_cloud_narration_resumes_and_retries_alignment(tmp_path, monkeypatch, segment_seconds):
    store = create_engine(f"sqlite:///{tmp_path / 'run.db'}")
    event.listen(store, "connect", database._enable_sqlite_foreign_keys)
    SQLModel.metadata.create_all(store)
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(cloud_voice, "time", SimpleNamespace(time=lambda: clock.now, monotonic=lambda: clock.now))
    root = SimpleNamespace(workspace_dir=tmp_path)
    monkeypatch.setattr(cloud_voice, "get_settings", lambda: root)
    monkeypatch.setattr(voice_generation_queue, "get_settings", lambda: root)
    prepared = []
    prepare = cloud_gpu.prepare_dispatch

    def dispatch(*args, **kwargs):
        prepared.append(args[2])
        return prepare(*args, **kwargs)

    monkeypatch.setattr(cloud_gpu, "prepare_dispatch", dispatch)
    fake_wav = io.BytesIO()
    with wave.open(fake_wav, "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\0\0" * (8000 * segment_seconds))
    voice_path = tmp_path / "ref.wav"
    voice_path.write_bytes(fake_wav.getvalue())
    calls, results, references = [], {}, []
    uncertain = True
    speech = ("海边灯塔" * 150)[:-1]

    def mock(request):
        if request.url.path.startswith("/tubeaifolw/narration/progress/"):
            return httpx.Response(200, json={"completed": 1, "audio": {
                str(i): {"filename": f"{i:032x}.wav", "type": "output", "subfolder": "TubeAiFolwNarration"}
                for i in (2, 5)
            }})
        if request.url.path == "/queue":
            return httpx.Response(200, json={"queue_running": [], "queue_pending": []})
        if request.url.path == "/upload/image":
            # Match the uploaded input exactly as ComfyUI does.
            name = request.read().split(b'filename="', 1)[1].split(b'"', 1)[0].decode()
            if not name.endswith(tuple(f"-{index}.wav" for index in range(1, 13))):
                references.append(request.content)
            return httpx.Response(200, json={"name": name, "subfolder": "", "type": "input"})
        assert request.url.path == "/view"
        return httpx.Response(200, content=fake_wav.getvalue())

    def submit(http, graph, key):
        nonlocal uncertain
        spec = graph["2"]["inputs"]
        ids = [item["index"] for item in json.loads(spec["manifest"])]
        calls.append((spec["engine"], ids))
        rows = []
        for index in ids:
            ok_audio = not (len(calls) == 1 and index == 2)
            aligned = index != 1 or spec["engine"] == "alignment"
            row = {"index": index, "alignment": [{"text": speech, "start_time": 0, "end_time": 1}] if aligned else []}
            if spec["engine"] != "alignment" and ok_audio:
                row["audio"] = {"filename": f"{index:032x}.wav", "type": "output", "subfolder": "TubeAiFolwNarration"}
            rows.append(row)
        results[key] = {"2": {"device": ["cuda:0"], "segments": [json.dumps(rows)]}}
        if uncertain:
            uncertain = False
            raise comfyui.SubmissionUnknown("unknown")
        return key

    monkeypatch.setattr(cloud_voice.shot_image_queue, "open_connection", lambda *_: httpx.Client(
        base_url="http://fixture", transport=httpx.MockTransport(mock)))
    monkeypatch.setattr(cloud_voice.cloud_tts, "readiness", lambda _: {"batch": True, "cuda_visible": True,
                        "alignment": True, "engines": {"IndexTTS": True}})
    if segment_seconds == 100:
        def visual(request):
            if request.url.path == "/queue":
                return httpx.Response(200, json={"queue_running": [], "queue_pending": []})
            if request.url.path == "/tubeaifolw/narration/resident":
                return httpx.Response(404)
            assert request.url.path == "/free"
            return httpx.Response(200)

        def readiness(client):
            if client.base_url.host == "visual":
                request = httpx.Request("GET", "http://visual/tubeaifolw/narration/readiness")
                httpx.Response(404, request=request).raise_for_status()
            return {"batch": True, "cuda_visible": True, "alignment": True, "engines": {"IndexTTS": True}}

        monkeypatch.setattr(cloud_voice.cloud_tts, "readiness", readiness)
        monkeypatch.setattr(cloud_voice.shot_image_queue, "open_connection", lambda *_: httpx.Client(
            base_url="http://visual", transport=httpx.MockTransport(visual)))
        monkeypatch.setattr(cloud_voice.cloud_tts, "open_connection", lambda *_: httpx.Client(
            base_url="http://fixture", transport=httpx.MockTransport(mock)))
    monkeypatch.setattr(comfyui, "submit", submit)
    monkeypatch.setattr(cloud_voice.cloud_tts, "_find_prompt", lambda _, key: key if key in results else "")
    monkeypatch.setattr(comfyui, "completed_outputs", lambda _, key: results[key])
    # Assemble PCM fixtures directly so queue recovery does not depend on an external executable.
    def run_ffmpeg(args):
        files = [Path(line[6:-1]) for line in Path(args[args.index("-i") + 1]).read_text().splitlines()]
        with wave.open(args[-1], "wb") as output:
            output.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            for file in files:
                with wave.open(str(file), "rb") as wav:
                    output.writeframes(wav.readframes(wav.getnframes()))

    monkeypatch.setattr(cloud_voice.tts_service, "run_ffmpeg", run_ffmpeg)
    monkeypatch.setattr(cloud_voice.tts_service, "probe_duration", cloud_voice.forced_subtitles.audio_duration)

    with Session(store) as session:
        session.add(VoiceProfile(id="voice", name="Voice", reference_audio_path=str(voice_path),
                                 config_json=json.dumps({"tts_engine": "index_tts", "language": "zh-CN"})))
        session.add(ShotImageConnection(port=8189, credential_id="fixture", ssh_host="fixture", remote_port=8188))
        session.commit()
        response = video_plans.create_plan_and_generate_audio(video_plans.VideoPlanRequest(
            title="Cloud", original_transcript=speech + "。", voice_profile_id="voice", cloud_port=8189,
        ), session)["data"]
        task_id = response["id"]
        assert response["execution"] == "cloud" and "cloud_config_json" not in response
        for index in range(2, 13):
            session.add(VideoTranscriptSegment(plan_id=response["plan_id"], position=index, text=speech + "。"))
        session.commit()
        voice_path.write_bytes(b"changed after queueing")

    def tick(count):
        for _ in range(count):
            clock.now += 10
            with Session(store) as session:
                assert cloud_voice.process_next(session)

    tick(1)
    with Session(store) as session:
        task = session.get(VoiceGenerationTask, task_id)
        assert (task.status, task.started_at, task.attempt_count) == ("queued", None, 0)
    tick(2 if segment_seconds == 100 else 1)  # Persist an interrupted submission.
    with Session(store) as session:
        task = session.get(VoiceGenerationTask, task_id)
        voice_generation_queue.pause_task(session, task)
        batch = session.exec(select(CloudVoiceBatch)).one()
        assert batch.status == "submission_unknown"
        batch.status = "submitting"
        session.commit()
    with Session(store) as session:
        cloud_voice.recover_interrupted_batches(session)
    tick(3)  # Reconcile, query, and archive the accepted partial result while paused.
    with Session(store) as session:
        task = session.get(VoiceGenerationTask, task_id)
        assert task.status == "paused"
        assert not cloud_voice.process_next(session)
        assert voice_generation_queue.serialize_task(session, task)["completed_segments"] == 3
        voice_generation_queue.resume_task(session, task)
    tick(2)  # Schedule and submit the resumed batch.
    with monkeypatch.context() as patch:
        downloads = []
        download = cloud_voice.cloud_tts.download_wav

        def preview(http, audio, target):
            downloads.append(audio["filename"])
            duration = download(http, audio, target)
            return 301 if audio["filename"] == f"{5:032x}.wav" else duration

        patch.setattr(cloud_voice.cloud_tts, "download_wav", preview)
        patch.setattr(comfyui, "completed_outputs", lambda *_: None)
        patch.setattr(comfyui, "prompt_queue_state", lambda *_: "running")
        tick(2)  # The same partial output can appear on consecutive polls.
        assert downloads == [f"{i:032x}.wav" for i in (2, 5)]
        with Session(store) as session:
            assert not session.get(VideoTranscriptSegment, (response["plan_id"], 5)).audio_path
            batch = session.exec(select(CloudVoiceBatch).where(CloudVoiceBatch.status == "remote")).one()
            assert batch.next_check == clock.now + 2
            segment = session.get(VideoTranscriptSegment, (response["plan_id"], 2))
            assert Path(segment.audio_path).is_file()
            assert segment.audio_duration == segment_seconds
    tick(11)  # Finish the resumed batch, remaining batches and final merge.
    with Session(store) as session:
        task = session.get(VoiceGenerationTask, task_id)
        pauses = cloud_voice.tts_service.load_segment_pauses(Path(task.output_path).parent, 12)
        assert len(pauses) == 12
        assert all(0.3 <= pause <= 0.6 for pause in pauses[:-1])
        assert pauses[-1] == 0.0
        assert (task.status, task.subtitle_status) == ("completed", "failed")
        assert task.duration == pytest.approx(12 * segment_seconds + sum(pauses))
        assert calls == [("IndexTTS", [1, 2, 3, 4]), ("IndexTTS", [2, 5, 6, 7]),
                         ("IndexTTS", [8, 9, 10, 11]), ("IndexTTS", [12])]
        assert references and all(fake_wav.getvalue() in content for content in references)
        voice_generation.retry_task_subtitles(task_id, session)
    tick(5)
    with Session(store) as session:
        task = session.get(VoiceGenerationTask, task_id)
        assert task.subtitle_status == "ready"
        assert len(prepared) >= len(calls) and set(prepared) == {"narration"}
        assert calls[-1] == ("alignment", [1]) and len(calls) == 5
        last = 11 * segment_seconds + sum(pauses[:-1])
        timing = f"{seconds_to_srt_time(last)} --> {seconds_to_srt_time(last + 1)}"
        assert timing in voice_generation_queue.spoken_subtitle_path(task).read_text(encoding="utf-8")


def test_batch_constraint_failure_stops_queue(tmp_path, monkeypatch):
    store = create_engine(f"sqlite:///{tmp_path / 'queue.db'}")
    event.listen(store, "connect", database._enable_sqlite_foreign_keys)
    SQLModel.metadata.create_all(store)

    def schedule(session, task):
        session.add(CloudVoiceBatch(id="batch", task_id=task.id, port=8189, kind="tts", items_json="[]"))
        session.commit()

    monkeypatch.setattr(cloud_voice, "_schedule", schedule)
    with Session(store) as session:
        task = VoiceGenerationTask(id="task", voice_profile_id="voice", voice_profile_name="Voice",
                                   text="test", output_filename="test.wav", queue_sequence=1,
                                   cloud_config_json='{"port":8189}')
        session.add(task)
        session.commit()
        assert cloud_voice.process_next(session)
        assert task.status == "failed" and "数据库约束冲突" in task.error_message
        assert not cloud_voice.process_next(session)


def test_qwen_cloud_speed_survives_profile_edits(tmp_path, monkeypatch):
    store = create_engine("sqlite://")
    event.listen(store, "connect", database._enable_sqlite_foreign_keys)
    SQLModel.metadata.create_all(store)
    settings = SimpleNamespace(workspace_dir=tmp_path)
    monkeypatch.setattr(cloud_voice, "get_settings", lambda: settings)
    monkeypatch.setattr(voice_generation_queue, "get_settings", lambda: settings)
    reference = tmp_path / "voice.wav"
    reference.write_bytes(b"reference")
    config = {"tts_engine": "qwen3_tts", "language": "en-US", "qwen_speed": 0.85, "cosyvoice_speed": 1.2}
    with Session(store) as session:
        voice = VoiceProfile(id="voice", name="Voice", reference_audio_path=str(reference),
                             config_json=json.dumps(config))
        session.add(voice)
        session.add(ShotImageConnection(port=8189, credential_id="fixture"))
        session.commit()
        response = video_plans.create_plan_and_generate_audio(video_plans.VideoPlanRequest(
            title="English", original_transcript="narration " * 600, english_mode="lines",
            voice_profile_id="voice", cloud_port=8189,
        ), session)["data"]
        voice.config_json = json.dumps({**config, "qwen_speed": 1.15})
        session.commit()
        task = session.get(VoiceGenerationTask, response["id"])
        assert json.loads(task.cloud_config_json)["speed"] == 0.85
        segments = voice_generation_queue.plan_segments(session, task.plan_id)
        assert [row.text for row in segments] == [("narration " * 600).strip()]


def test_serial_queue_recovers_waiters_and_keeps_port_between_batches():
    store = create_engine("sqlite://")
    SQLModel.metadata.create_all(store)
    with Session(store) as session:
        for seq, port in enumerate((8189, 8189, 8190), 1):
            session.add(VoiceGenerationTask(
                id=str(seq), voice_profile_id="v", voice_profile_name="Voice", text="test",
                output_filename="test.wav", queue_sequence=seq, cloud_config_json=json.dumps({"port": port}),
                status="running", started_at="old", attempt_count=1,
            ))
        active = CloudVoiceBatch(id="a", task_id="1", port=8189, kind="tts", items_json="[]",
                                 status="remote", prompt_id="prompt")
        waiting = CloudVoiceBatch(id="b", task_id="2", port=8189, kind="tts", items_json="[]")
        session.add_all([active, waiting])
        session.commit()
        cloud_voice.recover_interrupted_batches(session)
        second = session.get(VoiceGenerationTask, "2")
        assert (second.status, second.started_at, second.attempt_count) == ("queued", None, 0)
        assert cloud_voice._queue_heads(session) == {"1", "3"}
        active.next_check = cloud_voice.time.time() + 300
        other = session.get(VoiceGenerationTask, "3")
        other.status = "completed"
        session.commit()
        assert not cloud_voice.process_next(session)
        other.status = "running"
        first = session.get(VoiceGenerationTask, "1")
        first.status = "paused"
        session.commit()
        assert cloud_voice._queue_heads(session) == {"1", "3"}
        active.status = "done"
        first.status = "running"
        session.commit()
        assert cloud_voice._queue_heads(session) == {"1", "3"}
        first.status = "completed"
        session.commit()
        assert cloud_voice._queue_heads(session) == {"2", "3"}


def test_invalid_snapshot_and_distinct_forwards():
    store = create_engine("sqlite://")
    SQLModel.metadata.create_all(store)
    with Session(store) as session:
        for i, raw in enumerate(("{}", '{"port":8189,"narration_forward":18191}')):
            session.add(VoiceGenerationTask(id=str(i), voice_profile_id="v", voice_profile_name="Voice",
                                            text="test", output_filename="v.wav", queue_sequence=i,
                                            cloud_config_json=raw))
        session.commit()
        cloud_voice.recover_interrupted_batches(session)
        assert session.get(VoiceGenerationTask, "0").status == "failed"
        assert cloud_voice._queue_heads(session) == {"1"}
        assert cloud_voice._forward_port(session, 8189) == 18191
        assert cloud_voice._forward_port(session, 8190) == 18192


@pytest.mark.parametrize("uncertain", [False, True])
@pytest.mark.parametrize("legacy,same_voice", [(False, False), (True, True), (False, True)])
def test_qwen_tail_shared_submission(tmp_path, monkeypatch, uncertain, legacy, same_voice):
    store = create_engine(f"sqlite:///{tmp_path / 'mixed.db'}")
    SQLModel.metadata.create_all(store)
    root = SimpleNamespace(workspace_dir=tmp_path)
    monkeypatch.setattr(cloud_voice, "get_settings", lambda: root)
    monkeypatch.setattr(voice_generation_queue, "get_settings", lambda: root)
    monkeypatch.delenv("NARRATION_SUBMIT_BATCH", raising=False)
    monkeypatch.setattr(cloud_voice, "_open_connection", lambda *_: httpx.Client())
    monkeypatch.setattr(cloud_gpu, "require_empty_queue", lambda _: None)
    monkeypatch.setattr(cloud_voice, "_upload", lambda _, path, name: path.read_text())
    monkeypatch.setattr(cloud_voice.cloud_tts, "readiness", lambda _: dict(
        batch=True, cuda_visible=True, long_batch=True, mixed_qwen=not legacy, qwen_speed=True,
        engines={"Qwen3-TTS": True}))
    submitted = []
    primary_count = 1 if same_voice else 9
    total = primary_count + 3

    created = set()
    initial = {}

    def submit(_, workflow, key):
        if same_voice and not submitted and "B" not in created:
            indices = [row["index"] for row in json.loads(workflow["2"]["inputs"]["manifest"])]
            start = 1 + sum(map(len, initial.values()))
            assert indices == list(range(start, start + (4 if legacy else 12)))
            initial[key] = indices
            return key
        submitted.append(key)
        spec = workflow["2"]["inputs"]
        if same_voice:
            assert "3" not in workflow and "second_audio" not in spec
        else:
            assert [workflow[k]["inputs"]["audio"] for k in ("1", "3")] == ["A", "B"]
            assert spec["second_speed"] == 0.9
        rows = json.loads(spec["manifest"])
        assert [row["index"] for row in rows] == list(range(1, total + 1))
        assert [row.get("second", False) for row in rows] == ([False] * 4 if same_voice else [False] * 9 + [True] * 3)
        if uncertain:
            raise comfyui.SubmissionUnknown("lost response")
        return "prompt"

    monkeypatch.setattr(comfyui, "submit", submit)
    monkeypatch.setattr(cloud_voice.cloud_tts, "_find_prompt", lambda _, key: "prompt" if key == submitted[0] else "")
    def audio(i):
        return dict(filename=f"{i:032x}.wav", type="output", subfolder="TubeAiFolwNarration")

    def download(http, item, target):
        target.write_text(item["filename"])
        return 1.0

    monkeypatch.setattr(cloud_voice.cloud_tts, "download_wav", download)
    rows = [dict(index=i, audio=audio(i)) for i in range(total, 0, -1)]
    monkeypatch.setattr(comfyui, "completed_outputs", lambda _, key: {
        "2": {"device": ["cuda:0"], "segments": [json.dumps(
            [dict(index=i, audio=audio(i)) for i in initial[key]] if key in initial else rows)]}})
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(cloud_voice, "time", SimpleNamespace(time=lambda: clock.now))
    with Session(store) as session:
        session.add(ShotImageConnection(port=8189, credential_id="fixture", ssh_host="fixture"))
        for name, count in (("A", 13 if same_voice else 9), ("B", 11)):
            created.add(name)
            ref = tmp_path / f"{name}.wav"
            ref.write_text("A" if same_voice else name)
            session.add(VoiceProfile(id=name, name=name, reference_audio_path=str(ref),
                                     config_json=json.dumps({"tts_engine": "qwen3_tts", "language": "en-US"})))
            session.commit()
            data = video_plans.create_plan_and_generate_audio(video_plans.VideoPlanRequest(
                title=name, original_transcript="Hello world.", voice_profile_id=name, cloud_port=8189,
            ), session)["data"]
            task = session.get(VoiceGenerationTask, data["id"])
            task.cloud_config_json = json.dumps(dict(json.loads(task.cloud_config_json), speed=0.9))
            for i in range(2, count + 1):
                session.add(VideoTranscriptSegment(plan_id=data["plan_id"], position=i, text=f"{name}{i}"))
            session.commit()
            if name == "A" and same_voice:
                # Submit before B arrives. Leave A13 available for the next dispatch.
                for group in range(3 if legacy else 1):
                    for _ in range(2):
                        clock.now += 10
                        assert cloud_voice.process_next(session)
                    if legacy and group < 2:
                        for _ in range(2):
                            clock.now += 10
                            assert cloud_voice.process_next(session)
        if same_voice:
            for _ in range(2):
                clock.now += 10
                assert cloud_voice.process_next(session)
        for _ in range(2):
            assert cloud_voice.process_next(session)
        assert len(submitted) == 1
        voice_generation_queue.pause_task(session, task)
        cloud_voice.recover_interrupted_batches(session)
        for _ in range(4 if uncertain else 2):
            clock.now += 10
            assert cloud_voice.process_next(session)
        batches = session.exec(select(CloudVoiceBatch).where(CloudVoiceBatch.status != "done")).all()
        assert len(batches) == 2 and len(submitted) == 1
        for batch in batches:
            assert batch.status == "downloading"
            peer = batch.task_id == task.id
            expected = range(primary_count + 1, total + 1) if peer else range(1, primary_count + 1)
            start = 13 if same_voice and not peer else 1
            assert json.loads(batch.results_json) == [
                dict(index=i, audio=audio(n)) for i, n in enumerate(expected, start)]
        assert task.status == "paused"
        for _ in range(2):
            clock.now += 10
            assert cloud_voice.process_next(session)
        for batch in batches:
            assert batch.status == "done"
            owner = session.get(VoiceGenerationTask, batch.task_id)
            peer = batch.task_id == task.id
            expected = range(primary_count + 1, total + 1) if peer else range(1, primary_count + 1)
            start = 13 if same_voice and not peer else 1
            for i, n in enumerate(expected, start):
                assert cloud_voice._wav_path(owner, i).read_text() == audio(n)["filename"]
        assert task.status == "paused"
        voice_generation_queue.resume_task(session, task)
        cloud_voice._schedule(session, task)
        remaining = session.exec(select(CloudVoiceBatch).where(CloudVoiceBatch.status == "queued")).one()
        assert [row["index"] for row in json.loads(remaining.items_json)] == list(range(4, 12))


def test_v77_migration_allows_shared_cloud_running_tasks(tmp_path):
    from sqlalchemy.exc import IntegrityError
    from sqlmodel import create_engine
    from app.db.schema import bootstrap_or_upgrade

    engine = create_engine(f"sqlite:///{tmp_path / 'v76.db'}")
    with engine.begin() as connection:
        bootstrap_or_upgrade(connection, target_version=76, validate_fn=lambda _: None)
        connection.exec_driver_sql(
            "CREATE UNIQUE INDEX uq_voice_generation_tasks_running "
            "ON voice_generation_tasks (status) WHERE status = 'running'"
        )
    with engine.begin() as connection:
        bootstrap_or_upgrade(connection, target_version=77, validate_fn=lambda _: None)

    with Session(engine) as session:
        session.add(VoiceProfile(id="p1", name="v", reference_audio_path="ref.wav", config_json="{}"))
        session.commit()
        session.add(VoiceGenerationTask(
            id="c1", voice_profile_id="p1", voice_profile_name="v", text="a",
            output_filename="a.wav", status="running", queue_sequence=1, cloud_config_json='{"port":8189}',
        ))
        session.add(VoiceGenerationTask(
            id="c2", voice_profile_id="p1", voice_profile_name="v", text="b",
            output_filename="b.wav", status="running", queue_sequence=2, cloud_config_json='{"port":8189}',
        ))
        session.commit()
        session.add(VoiceGenerationTask(
            id="l1", voice_profile_id="p1", voice_profile_name="v", text="c",
            output_filename="c.wav", status="running", queue_sequence=3, cloud_config_json="",
        ))
        session.commit()
        session.add(VoiceGenerationTask(
            id="l2", voice_profile_id="p1", voice_profile_name="v", text="d",
            output_filename="d.wav", status="running", queue_sequence=4, cloud_config_json="",
        ))
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()
