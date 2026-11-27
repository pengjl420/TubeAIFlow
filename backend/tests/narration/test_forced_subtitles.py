import wave
from contextlib import nullcontext
from types import SimpleNamespace

from app.services.narration import forced_subtitles


def test_original_and_spoken_use_the_model_boundaries(tmp_path, monkeypatch):
    wav = tmp_path / "sample.wav"
    with wave.open(str(wav), "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        audio.writeframes(bytes(16000 * 2 * 3))

    def align(**_kwargs):
        items = [
            SimpleNamespace(text=text, start_time=index / 2, end_time=index / 2 + 0.25)
            for index, text in enumerate(("一", "二", "三", "四"), start=1)
        ]
        return [SimpleNamespace(items=items)]

    monkeypatch.setattr(forced_subtitles, "_load_aligner", lambda: nullcontext(
        SimpleNamespace(align=align)
    ))
    sources = [(wav, "「一二，」\n三四！"), (wav, "一二；三四！")]

    original = forced_subtitles.generate_srt(sources, "original", "Chinese")
    spoken = forced_subtitles.generate_srt(sources, "spoken", "Chinese")

    assert original.count(" --> ") == 3
    assert "00:00:03,500 --> 00:00:05,250\n一二；三四！" in original
    assert spoken.count(" --> ") == 4
    assert spoken.splitlines()[2::4] == ["一二", "三四", "一二", "三四"]
    assert "00:00:04,500 --> 00:00:05,250\n三四\n" in spoken


def test_spoken_split_uses_punctuation_without_splitting_numbers_or_by_width():
    source = "（开头）！甲、乙：丙…丁。Hello,world! 3.14; " + "没有断句标点的长字幕" * 4
    assert forced_subtitles._subtitle_chunks(source, "spoken") == [
        "（开头）", "甲", "乙", "丙", "丁", "Hello", "world", "3.14",
        "没有断句标点的长字幕" * 4,
    ]
