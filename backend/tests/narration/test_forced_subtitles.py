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
    assert spoken.count(" --> ") == 2
    assert spoken.splitlines()[2::4] == ["一二三四", "一二三四"]
    assert "00:00:03,500 --> 00:00:05,250\n一二三四\n" in spoken


def test_spoken_split_uses_punctuation_without_splitting_numbers_or_by_width():
    source = "（开头）！甲、乙：丙…丁。Hello,world! 3.14; " + "没有断句标点的长字幕" * 4
    assert forced_subtitles._subtitle_chunks(source, "spoken") == [
        "（开头）", "甲", "乙", "丙", "丁", "Hello", "world", "3.14",
        "没有断句标点的长字幕" * 4,
    ]


def test_spoken_balances_long_clause_and_absorbs_zero_duration_intro():
    words = ("Ultimately this narrow passage carved through solid bedrock reminds us that "
             "the biblical narrative did not unfold in a distant mythical vacuum").split()
    items = [SimpleNamespace(text=word, start_time=i * 0.4, end_time=(i + 1) * 0.4)
             for i, word in enumerate(words)]
    items[0].end_time = 0
    result = forced_subtitles.srt_from_spoken_alignment(
        "Ultimately, " + " ".join(words[1:]), items, len(words) * 0.4)
    blocks = result.strip().split("\n\n")
    assert len(blocks) >= 2
    displayed = []
    for block in blocks:
        _, timing, *lines = block.splitlines()
        assert 1 <= len(lines) <= 2
        assert all(len(line) <= 42 for line in lines)
        content = " ".join(lines).split()
        assert len(content) >= 3
        start = len(displayed) * 400
        displayed.extend(content)
        end = len(displayed) * 400
        assert 1000 <= end - start <= 6000
        assert timing == (f"{forced_subtitles.seconds_to_srt_time(start / 1000)} --> "
                          f"{forced_subtitles.seconds_to_srt_time(end / 1000)}")
    assert displayed == words


def test_spoken_preserves_internal_punctuation_and_split_tokens():
    items = [SimpleNamespace(text=word, start_time=i / 2, end_time=(i + 1) / 2)
             for i, word in enumerate(["Hezekiah's", "pitch", "black", "tunnel", "314"])]
    result = forced_subtitles.srt_from_spoken_alignment(
        "Hezekiah's pitch-black tunnel 3.14!", items, 3)
    assert "Hezekiah's pitch-black tunnel 3.14" in result


def test_tiny_cue_uses_only_available_segment_silence():
    item = SimpleNamespace(text="Now", start_time=0, end_time=0)
    result = forced_subtitles.srt_from_spoken_segments([("Now", [item], 0.8), ("Now", [item], 2)])
    assert "00:00:00,000 --> 00:00:00,800" in result
    assert "00:00:00,800 --> 00:00:01,800" in result


def test_spoken_and_generate_srt_shift_offsets_by_segment_pauses(tmp_path, monkeypatch):
    wav = tmp_path / "sample.wav"
    with wave.open(str(wav), "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        audio.writeframes(bytes(16000 * 2 * 2))

    items = [
        SimpleNamespace(text=text, start_time=index * 0.4, end_time=index * 0.4 + 0.3)
        for index, text in enumerate(("甲", "乙"), start=1)
    ]
    spoken = forced_subtitles.srt_from_spoken_segments(
        [("甲乙", items, 2.0), ("甲乙", items, 2.0)],
        pauses=[0.45, 0.0],
    )
    assert "00:00:00,400 --> 00:00:01,400\n甲乙" in spoken
    assert "00:00:02,850 --> 00:00:03,850\n甲乙" in spoken

    monkeypatch.setattr(forced_subtitles, "_load_aligner", lambda: nullcontext(
        SimpleNamespace(align=lambda **_kwargs: [SimpleNamespace(items=items)])
    ))
    generated = forced_subtitles.generate_srt(
        [(wav, "甲乙"), (wav, "甲乙")], "spoken", "Chinese", pauses=[0.45, 0.0]
    )
    assert "00:00:02,850 --> 00:00:03,850\n甲乙" in generated
