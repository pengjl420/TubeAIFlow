from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.integrations.tts.cantonese_qc import compare_text
from app.integrations.tts.cosyvoice_runner import synthesize_verified_chunks


def test_cantonese_comparison_handles_script_and_year_spelling():
    def simplify(text):
        return text.replace("糧", "粮")

    assert compare_text("一三五二年，有糧食。", "1352年有粮食", simplify) == ("passed", [])
    assert compare_text("一三五二年", "1353年", simplify)[0] == "review"
    status, differences = compare_text("附近没有粮食", "附近没有粮食今天已经下雨", simplify)
    assert status == "retry"
    assert differences == [{"type": "insert", "expected": "", "heard": "今天已经下雨"}]


def test_cosyvoice_only_retries_the_failed_chunk(tmp_path):
    wav = Mock(shape=(1, 24000))
    wav.cpu.return_value = wav
    torch = Mock()
    torch.cat.return_value = wav
    model = SimpleNamespace(
        sample_rate=24000,
        frontend=SimpleNamespace(text_normalize=Mock(return_value=["第一句", "第二句"])),
        inference_zero_shot=Mock(return_value=[{"tts_speech": wav}]),
    )
    verify = Mock(side_effect=[{"status": "passed"}, {"status": "retry"}, {"status": "passed"}])
    set_seed, audit = Mock(), []
    chunks = synthesize_verified_chunks(
        model, torch, Mock(), verify, set_seed, {"segment_id": "0001", "text": "第一句。第二句。"},
        tmp_path / "0001.wav", "参考文字", "reference.wav", "voice",
        SimpleNamespace(max_attempts=2, speed=1, seed_round=0), audit, 42,
    )
    assert len(chunks) == 2
    assert [call.args[0] for call in model.inference_zero_shot.call_args_list] == ["第一句", "第二句", "第二句"]
    assert [row["start"] for row in audit] == [0, 1, 1]
    assert audit[1]["seed"] != audit[2]["seed"]
    assert [call.args[0] for call in set_seed.call_args_list] == [row["seed"] for row in audit]


def test_uncertain_chunk_leaves_a_review_clip(tmp_path):
    wav = Mock(shape=(1, 24000))
    torch = Mock()
    torch.cat.return_value = wav
    model = SimpleNamespace(
        sample_rate=24000,
        frontend=SimpleNamespace(text_normalize=Mock(return_value=["皇觉寺"])),
        inference_zero_shot=Mock(return_value=[{"tts_speech": wav}]),
    )
    def save(path, *_):
        Path(path).write_bytes(b"review")

    torchaudio = SimpleNamespace(save=save)
    with pytest.raises(RuntimeError, match="粤语内容待复核"):
        synthesize_verified_chunks(
            model, torch, torchaudio, Mock(return_value={"status": "review", "transcript": "黄觉寺"}),
            Mock(), {"segment_id": "0001", "text": "皇觉寺"}, tmp_path / "0001.wav",
            "参考文字", "reference.wav", "voice", SimpleNamespace(max_attempts=2, speed=1, seed_round=0),
            [], 42,
        )
    assert (tmp_path / "0001.review.wav").is_file()
    assert not (tmp_path / "0001.wav").exists()
