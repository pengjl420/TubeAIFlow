from pathlib import Path
from types import SimpleNamespace

import pytest

from app.models.narration import VoiceProfile
from app.services.narration import transcript_segments, tts_service
from app.services.narration import tts_checkpoint


@pytest.mark.parametrize("length", [600, 1100, 1200, 1300, 2201, 50000])
def test_chinese_transcript_stays_within_bounds_and_keeps_all_text(length):
    text = "字" * length
    segments, enforce_limits = transcript_segments.plan_transcript(text)
    assert enforce_limits
    assert "".join(segments) == text
    assert all(600 <= transcript_segments.character_count(item) <= 1100 for item in segments)


@pytest.mark.parametrize("length", [599, 1101, 1150, 1199])
def test_chinese_transcript_rejects_totals_that_cannot_be_partitioned(length):
    with pytest.raises(ValueError, match=f"共 {length} 字"):
        transcript_segments.plan_transcript("字" * length)


def test_planner_prefers_newlines_then_sentence_ends_and_counts_non_whitespace():
    left = "甲" * 899 + "。"
    right = "乙" * 799 + "！"
    assert transcript_segments.plan_transcript(left + right)[0] == [left, right]
    text = "  " + left + " \r\n\r\n" + right + " "
    assert transcript_segments.plan_transcript(text)[0] == [left + "\n", right]
    assert transcript_segments.character_count("中 A\u30001。") == 4
    assert transcript_segments.plan_transcript(" First.\r\n\r\n Second! ") == (["First.", "Second!"], False)


@pytest.mark.parametrize("retry_duration", [300.0, 301.0])
def test_wav_limit_can_shift_a_boundary_before_merging(tmp_path, monkeypatch, retry_duration):
    reference = tmp_path / "reference.wav"
    reference.write_bytes(b"reference")
    monkeypatch.setattr(tts_service, "get_settings", lambda: SimpleNamespace(workspace_dir=tmp_path))
    monkeypatch.setattr(tts_service, "_validate_configuration", lambda voice, segments: ("qwen3_tts", reference))
    monkeypatch.setattr(tts_checkpoint, "complete_wav", lambda path: True)
    monkeypatch.setattr(tts_service, "probe_duration", lambda path: float(path.read_text()))
    attempts = []
    merges = []

    def synthesize(engine, voice, reference, segments, directory, logs):
        attempts.append([segment.text for segment in segments])
        durations = (330.0, 200.0) if len(attempts) == 1 else (retry_duration, 260.0)
        _, results_path, _ = tts_service._prepare_batch_files(segments, directory, logs)
        results = []
        for segment, duration in zip(segments, durations):
            path = tts_service.batch_wav_path(directory, segment.segment_id)
            path.write_text(str(duration))
            results.append({"segment_id": segment.segment_id, "success": True, "sha256": tts_service.sha256_file(path)})
        tts_service.write_json(results_path, results)

    def merge(args):
        merges.append(args)
        if len(merges) == 1:
            raise RuntimeError("merge interrupted after publishing the pair")
        Path(args[-1]).write_text("560.0")

    monkeypatch.setattr(tts_service, "_run_tts_batch", synthesize)
    monkeypatch.setattr(tts_service, "run_ffmpeg", merge)
    voice = VoiceProfile(id="voice", name="Narrator", reference_audio_path=str(reference))
    texts = ["甲" * 1100 + "\n", "乙" * 900]
    if retry_duration > 300:
        with pytest.raises(RuntimeError, match=r"第 1 段共 1100 字，音频时长 330.00 秒"):
            tts_service.generate_segmented_audio("task", voice, texts, "test.wav", enforce_segment_limits=True)
        assert not merges
    else:
        with pytest.raises(RuntimeError, match="merge interrupted"):
            tts_service.generate_segmented_audio("task", voice, texts, "test.wav", enforce_segment_limits=True)
        result = tts_service.generate_segmented_audio("task", voice, texts, "test.wav", enforce_segment_limits=True)
        assert [segment["text"] for segment in result["segments"]] == attempts[1]
        assert [segment["duration"] for segment in result["segments"]] == [300.0, 260.0]
        assert len(merges) == 2
        assert len(attempts) == 2
    assert "".join(attempts[1]) == "".join(texts)
    assert all(600 <= transcript_segments.character_count(item) <= 1100 for item in attempts[1])
