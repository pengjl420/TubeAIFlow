import json

import pytest

from app.services.publish_contract import artifact, dimensions, read_starts, validate_kit


def test_delayed_start_and_repeated_labels():
    srt = b"8\r\n00:00:02,100 --> 00:00:08,000\r\nHello\r\n\r\n8\r\n01:00:01,200 --> 01:00:02,000\r\nAgain"
    assert read_starts(srt) == [2100, 3601200]
    for bad in [
        b"",
        b"broken",
        srt.replace(b"02,100", b"08,000"),
        srt.replace(b"01:00:", b"01:90:"),
    ]:
        with pytest.raises(ValueError):
            read_starts(bad)


def test_artifact_rejects_links_and_invalid_images(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    file = tmp_path / "other.png"
    file.write_bytes(b"not a PNG")
    with pytest.raises(ValueError):
        dimensions(file.read_bytes())
    try:
        (work / "thumbnail.png").symlink_to(file)
    except OSError:
        pytest.skip("symlinks unavailable")
    with pytest.raises(ValueError):
        artifact(tmp_path, "thumbnail.png")


def test_contract_errors():
    with pytest.raises(ValueError, match="重复"):
        validate_kit(b'{"title":"a","title":"b"}', [0], True)
    with pytest.raises(ValueError, match="schema_version"):
        validate_kit(json.dumps({"title": "a"}).encode(), [0], True)
