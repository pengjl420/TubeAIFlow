import io
import json
import wave
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from sqlmodel import Session, create_engine

from app.api import cloud_tts as api
from app.integrations import comfyui
from app.models.cloud_gpu import CloudGPUInstance, GPUDispatch
from app.models.cloud_tts import CloudTTSTest
from app.models.cloud_voice_batch import CloudVoiceBatch
from app.models.narration import VoiceProfile
from app.models.shot_image import ShotImageConnection, ShotImageJob
from app.services.narration import cloud_tts


def _wav_bytes():
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\0\0" * 8000)
    return buffer.getvalue()


def test_ssh_only_client_omits_empty_authorization():
    with comfyui.client(18191, "") as client:
        assert "authorization" not in client.headers


def test_qwen_english_cloud_workflow():
    engine = cloud_tts.ENGINES[("qwen3_tts", "en-US")]
    task = SimpleNamespace(engine=engine, language="en-US", text="A short narration.",
                           reference_text="Reference speech.", speed=0.85, require_gpu=True, align=True)
    graph = cloud_tts.workflow(task, "reference.wav")
    assert graph["2"]["inputs"]["engine"] == "Qwen3-TTS"
    assert graph["2"]["inputs"]["speed"] == 0.85
    cloud_tts.check_speed({}, engine, 1.0)
    cloud_tts.check_speed({"qwen_speed": True}, engine, 0.85)
    with pytest.raises(comfyui.ComfyError):
        cloud_tts.check_speed({}, engine, 0.85)
    assert graph["2"]["inputs"]["reference_text"] == task.reference_text
    assert graph["4"]["inputs"]["language"] == "English"


@pytest.mark.parametrize("include_alignment", [True, False])
def test_cloud_tts_snapshots_voice_and_recovers_unknown_submission(tmp_path, monkeypatch, include_alignment):
    db = create_engine(f"sqlite:///{tmp_path / 'test.sqlite'}")
    for model in (CloudTTSTest, VoiceProfile, ShotImageConnection, CloudGPUInstance, GPUDispatch, CloudVoiceBatch, ShotImageJob):
        model.__table__.create(db)
    original = tmp_path / "voice.wav"
    original.write_bytes(_wav_bytes())
    monkeypatch.setattr(api, "get_settings", lambda: SimpleNamespace(workspace_dir=tmp_path))
    request = api.CreateTest(connection_port=8188, voice_id="voice", text="測試，配音。", align=True, request_id=uuid4())
    with Session(db) as session:
        session.add(ShotImageConnection(port=8188, ssh_host="host.example", ssh_user="user",
                                        credential_id="credential"))
        session.add(VoiceProfile(id="voice", name="音色", reference_audio_path=str(original),
                                 config_json=json.dumps({"tts_engine": "cosyvoice", "language": "yue-HK",
                                                         "reference_audio_text": "參考原稿", "cosyvoice_speed": 1.2})))
        session.commit()
        test = api.create_test(request, session)["data"]
        assert api.create_test(request, session)["data"]["id"] == test["id"]
    original.unlink()
    prompt = "cloud-test-id"
    filename = f"tubeaifolw-narration-{test['id']}.wav"
    submissions = []
    def handle(call):
        match call.url.path:
            case "/system_stats":
                return httpx.Response(200, json={"devices": [{"name": "cuda:0 Test GPU", "type": "cuda"}]})
            case "/tubeaifolw/narration/readiness":
                return httpx.Response(200, json={"protocol": 1, "engines": {"CosyVoice2": True}, "alignment": True})
            case "/object_info":
                return httpx.Response(200, json=dict.fromkeys((
                    "LoadAudio", "TubeAiFolwNarrationTTS", "TubeAiFolwNarrationSaveWav", "TubeAiFolwNarrationAlign",
                )))
            case "/upload/image":
                assert filename.encode() in call.read()
                assert _wav_bytes() in call.read()
                return httpx.Response(200, json={"name": filename, "subfolder": "", "type": "input"})
            case "/prompt":
                data = json.loads(call.read())
                submissions.append(data)
                raise httpx.ReadTimeout("response lost", request=call)
            case "/history":
                return httpx.Response(200, json={})
            case "/queue":
                if not submissions:
                    return httpx.Response(200, json={"queue_pending": [], "queue_running": []})
                return httpx.Response(200, json={"queue_pending": [],
                                                "queue_running": [[0, prompt, {}, {"client_id": test["id"]}]]})
            case "/history/cloud-test-id":
                return httpx.Response(200, json={prompt: {
                    "status": {"completed": True},
                    "outputs": {
                        "3": {"audio": [{"filename": "a" * 32 + ".wav", "subfolder": "TubeAiFolwNarration",
                                         "type": "output"}], "device": ["cuda:0 · Test GPU"]},
                        "4": {"timestamps": [json.dumps([
                            {"text": "測試", "start_time": 0, "end_time": 0.4},
                            {"text": "配音", "start_time": 0.5, "end_time": 1},
                        ])]} if include_alignment else {"alignment_error": ["Forced alignment failed"]},
                    },
                }})
            case "/view":
                return httpx.Response(200, content=_wav_bytes())
            case _:
                raise AssertionError(call.url)

    transport = httpx.MockTransport(handle)
    monkeypatch.setattr(cloud_tts, "open_connection", lambda *_: httpx.Client(
        base_url="http://127.0.0.1:18191", transport=transport,
    ))
    for phase in ("submission_unknown", "remote", "downloading", "succeeded"):
        # Each phase runs in a fresh session, as it would after a process restart.
        with Session(db) as session:
            job = session.get(CloudTTSTest, test["id"])
            job.next_check = 0
            session.commit()
            assert cloud_tts.process_next(session)
            assert job.status == phase, job.error
    assert len(submissions) == 1
    assert submissions[0]["prompt"]["2"]["inputs"]["speed"] == 1.2
    assert submissions[0]["prompt"]["2"]["inputs"]["reference_text"] == "參考原稿"
    assert submissions[0]["prompt"]["4"]["inputs"]["language"] == "Cantonese"
    assert submissions[0]["prompt"]["4"]["inputs"]["text"] == "測試 配音"
    with Session(db) as session:
        result = api.list_tests(session)["data"][0]
        assert result["duration"] == 1
        assert result["device"] == "cuda:0 · Test GPU"
        assert "reference_text" not in result
        assert api.get_audio(test["id"], True, session).headers["content-disposition"].startswith("attachment")
        assert result["has_srt"] is include_alignment
        if include_alignment:
            # Reconciliation preserves both raw timestamps. The spoken SRT merges short cues.
            assert result["alignment"] == [
                {"text": "測試", "start_time": 0, "end_time": 0.4},
                {"text": "配音", "start_time": 0.5, "end_time": 1},
            ]
            assert Path(api.get_subtitle(test["id"], session).path).read_text(encoding="utf-8") == (
                "1\n00:00:00,000 --> 00:00:01,000\n測試配音\n"
            )
        else:
            assert "未生成 SRT" in result["error"]
            with pytest.raises(api.HTTPException) as error:
                api.get_subtitle(test["id"], session)
            assert error.value.status_code == 404
