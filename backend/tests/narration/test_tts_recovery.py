import json
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.infrastructure.process_runner import TaskCancelledError
from app.integrations.tts import runner_io
from app.models.narration import VoiceProfile
from app.providers.tts import TTSSegment
from app.services.narration import tts_service
from app.services.narration.tts_checkpoint import TTSCheckpoint, checkpoint_progress


class TtsRecoveryTests(unittest.TestCase):
    def test_atomic_json_write_retries_transient_windows_lock(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tts_progress.json"
            real_replace = runner_io.os.replace
            calls = 0

            def locked_once(source, target):
                nonlocal calls
                calls += 1
                if calls == 1:
                    raise PermissionError(5, "file is in use")
                return real_replace(source, target)

            with (
                patch.object(runner_io.os, "replace", side_effect=locked_once),
                patch.object(runner_io.time, "sleep") as sleep,
            ):
                runner_io.write_json(path, {"status": "running"})

            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"status": "running"})
            self.assertEqual(calls, 2)
            sleep.assert_called_once()
            self.assertEqual(list(path.parent.glob("*.tmp")), [])


def write_wav(path: Path, sample: int) -> None:
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        audio.writeframes(bytes((sample, 0)) * 8000)


@pytest.fixture
def generation(tmp_path, monkeypatch):
    reference = tmp_path / "reference.wav"
    write_wav(reference, 1)
    profile = VoiceProfile(id="voice", name="Narrator", reference_audio_path=str(reference))
    monkeypatch.setattr(tts_service, "get_settings", lambda: SimpleNamespace(workspace_dir=tmp_path))
    monkeypatch.setattr(tts_service, "_validate_configuration", lambda *_: ("qwen3_tts", reference))

    def probe(path):
        with wave.open(str(path), "rb") as audio:
            return audio.getnframes() / audio.getframerate()

    monkeypatch.setattr(tts_service, "probe_duration", probe)
    monkeypatch.setattr(tts_service, "run_ffmpeg", lambda args: write_wav(Path(args[-1]), 5))
    output = tmp_path / "voice_generations" / "task"

    def generate():
        return tts_service.generate_segmented_audio("task", profile, ["First", "Second", "Third"], "talk.wav")

    return generate, output, reference


@pytest.mark.parametrize("interruption", [TaskCancelledError, KeyboardInterrupt])
def test_recovers_only_valid_completed_segments(generation, monkeypatch, interruption):
    generate, output, _ = generation
    batches = []
    first_hash = None

    def synthesize(_engine, _voice, _reference, segments, directory, logs):
        nonlocal first_hash
        batches.append([segment.segment_id for segment in segments])
        _, results_path, _ = tts_service._prepare_batch_files(segments, directory, logs)
        results = []
        for index, segment in enumerate(segments):
            path = tts_service.batch_wav_path(directory, segment.segment_id)
            write_wav(path, index + len(batches))
            digest = runner_io.sha256_file(path)
            results.append({"segment_id": segment.segment_id, "success": True, "sha256": digest})
            runner_io.write_json(results_path, results)
            if len(batches) == 1 and index == 0:
                first_hash = digest
            if len(batches) == 1 and index == 1:
                # Simulate a changed WAV that still has a valid header and duration.
                write_wav(path, 8)
                raise interruption("stopped")

    monkeypatch.setattr(tts_service, "_run_tts_batch", synthesize)
    with pytest.raises(interruption):
        generate()
    assert checkpoint_progress(output, 3) == 2

    failed_merge = output / "talk.wav"
    write_wav(failed_merge, 7)
    original_merge = failed_merge.read_bytes()

    def interrupt_merge(args):
        Path(args[-1]).write_bytes(b"partial")
        raise RuntimeError("merge stopped")

    monkeypatch.setattr(tts_service, "run_ffmpeg", interrupt_merge)
    with pytest.raises(RuntimeError, match="merge stopped"):
        generate()
    assert failed_merge.read_bytes() == original_merge
    assert checkpoint_progress(output, 3) == 3

    monkeypatch.setattr(tts_service, "run_ffmpeg", lambda args: write_wav(Path(args[-1]), 6))
    merged = generate()
    assert batches == [["talk_0001", "talk_0002", "talk_0003"], ["talk_0002", "talk_0003"]]
    assert [segment["text"] for segment in merged["segments"]] == ["First", "Second", "Third"]
    assert runner_io.sha256_file(output / "segments" / "talk_0001.wav") == first_hash
    assert not list(output.glob("*.partial.wav"))


def test_legacy_task_reuses_only_successful_complete_matching_wavs(generation, monkeypatch):
    generate, output, _ = generation
    legacy = output / "segments"
    legacy.mkdir(parents=True)
    _, results_path, _ = tts_service._prepare_batch_files(
        [TTSSegment("talk_0001", "First"), TTSSegment("talk_0002", "Second"), TTSSegment("talk_0003", "Old text")],
        legacy, output / "logs",
    )
    for index in range(1, 4):
        path = legacy / f"talk_{index:04d}.wav"
        write_wav(path, index)
        if index == 2:
            path.write_bytes(path.read_bytes()[:-10])
    runner_io.write_json(results_path, [
        {"segment_id": f"talk_{index:04d}", "success": True} for index in range(1, 4)
    ])
    first = legacy / "talk_0001.wav"
    original_stat = first.stat().st_mtime_ns

    def synthesize(_engine, _voice, _reference, segments, directory, logs):
        assert [segment.segment_id for segment in segments] == ["talk_0002", "talk_0003"]
        _, result, _ = tts_service._prepare_batch_files(segments, directory, logs)
        entries = []
        for segment in segments:
            path = tts_service.batch_wav_path(directory, segment.segment_id)
            write_wav(path, 9)
            entries.append({"segment_id": segment.segment_id, "success": True, "sha256": runner_io.sha256_file(path)})
        runner_io.write_json(result, entries)

    monkeypatch.setattr(tts_service, "_run_tts_batch", synthesize)
    generate()
    assert first.stat().st_mtime_ns == original_stat


def test_changed_reference_cannot_be_mixed_with_checkpoint(generation, monkeypatch):
    generate, _, reference = generation

    def interrupt(*_):
        raise KeyboardInterrupt

    monkeypatch.setattr(tts_service, "_run_tts_batch", interrupt)
    with pytest.raises(KeyboardInterrupt):
        generate()
    write_wav(reference, 2)
    with pytest.raises(RuntimeError, match="音色或引擎配置已变化"):
        generate()


def test_recovers_wav_moved_before_checkpoint_commit(tmp_path):
    output = tmp_path / "task"
    (output / "segments").mkdir(parents=True)
    (output / "logs").mkdir()
    texts = {"talk_0001": "First"}
    checkpoint = TTSCheckpoint(output, "signature", texts)
    batch = checkpoint.new_batch()
    source = checkpoint.audio_path("talk_0001", batch.name)
    write_wav(source, 1)
    checkpoint.segments["talk_0001"] = checkpoint.entry(source, 1.0, batch.name)
    checkpoint.save()
    source.replace(output / "segments" / "talk_0001.wav")

    recovered = TTSCheckpoint(output, "signature", texts)
    recovered.validate_entries()
    assert recovered.segments["talk_0001"]["source"] is None
    recovered.publish_segments()


def test_cantonese_checkpoint_discards_pre_verification_audio(tmp_path):
    output = tmp_path / "task"
    (output / "logs").mkdir(parents=True)
    texts = {"talk_0001": "第一句", "talk_0002": "第二句"}
    checkpoint = TTSCheckpoint(output, "signature", texts)
    batch = checkpoint.new_batch()
    for segment_id in texts:
        audio = checkpoint.audio_path(segment_id, batch.name)
        write_wav(audio, 1)
        checkpoint.segments[segment_id] = checkpoint.entry(audio, 1.0, batch.name)
    checkpoint.segments["talk_0002"]["cantonese_verified"] = True
    checkpoint.save()

    recovered = TTSCheckpoint(output, "signature", texts, verify_cantonese=True)
    recovered.validate_entries()
    assert list(recovered.segments) == ["talk_0002"]


def test_merge_segment_outputs_inserts_random_pauses_and_persists_them(tmp_path, monkeypatch):
    output_dir = tmp_path / "task"
    seg_dir = output_dir / "segments"
    seg_dir.mkdir(parents=True)
    seg1 = seg_dir / "talk_0001.wav"
    seg2 = seg_dir / "talk_0002.wav"
    seg3 = seg_dir / "talk_0003.wav"
    write_wav(seg1, 1)
    write_wav(seg2, 2)
    write_wav(seg3, 3)

    chosen = iter([350, 525])
    monkeypatch.setattr(tts_service, "_random_segment_pause_ms", lambda: next(chosen))

    concat_durations: list[float] = []

    def fake_ffmpeg(args):
        files = [Path(line[6:-1]) for line in Path(args[args.index("-i") + 1]).read_text(encoding="utf-8").splitlines()]
        with wave.open(args[-1], "wb") as output:
            output.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            for file in files:
                with wave.open(str(file), "rb") as wav:
                    concat_durations.append(wav.getnframes() / wav.getframerate())
                    output.writeframes(wav.readframes(wav.getnframes()))

    def probe(path):
        with wave.open(str(path), "rb") as wav:
            return wav.getnframes() / wav.getframerate()

    monkeypatch.setattr(tts_service, "run_ffmpeg", fake_ffmpeg)
    monkeypatch.setattr(tts_service, "probe_duration", probe)

    result = tts_service.merge_segment_outputs(
        output_dir,
        "talk.wav",
        [
            {"index": 1, "text": "First", "filename": seg1.name, "output_path": str(seg1), "duration": 1.0},
            {"index": 2, "text": "Second", "filename": seg2.name, "output_path": str(seg2), "duration": 1.0},
            {"index": 3, "text": "Third", "filename": seg3.name, "output_path": str(seg3), "duration": 1.0},
        ],
        "voice-generation-task",
    )

    assert concat_durations == [1.0, 0.35, 1.0, 0.525, 1.0]
    assert result["duration"] == pytest.approx(3.875)
    assert [item["pause_after"] for item in result["segments"]] == [0.35, 0.525, 0.0]
    assert tts_service.load_segment_pauses(output_dir, 3) == [0.35, 0.525, 0.0]
    assert not list((output_dir / "logs").glob("pauses-*"))


if __name__ == "__main__":
    unittest.main()
