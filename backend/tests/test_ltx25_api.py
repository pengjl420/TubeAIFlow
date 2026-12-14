import json
from pathlib import Path

from app.api.shot_connections import _video_node_choices
from app.services.shot_workflows import VideoWorkflow, _compile_video


def test_ltx25_remote_template():
    template = Path(__file__).resolve().parents[2] / "examples" / "video_ltx2_5_i2v_api1_no_audio.json"
    raw = template.read_text(encoding="utf-8")
    output, = _video_node_choices(json.loads(raw))
    assert output["id"] == "75"
    assert [item["id"] for item in output["inputs"]] == ["395"]
    assert "398:376" in {item["id"] for item in output["prompts"]}
    assert "398:362" in {item["id"] for item in output["durations"]}
    config = VideoWorkflow(workflow=raw, input_node="395", positive_node="398:376",
                           output_node="75", duration_node="398:362")
    compiled, legacy = _compile_video(config, "Slow pan", "shot1", 5001)
    graph = json.loads(compiled)
    assert not legacy
    assert graph["398:376"]["inputs"]["value"] == "Slow pan"
    assert graph["398:362"]["inputs"]["value"] == 6
    assert graph["398:361"]["inputs"]["value"] == 24
    save = graph["75"]["inputs"]
    assert save["filename_prefix"] == "TubeAiFolw/shot1"
    assert save["format"] == "mp4"
    assert "audio" not in graph[save["video"][0]]["inputs"]


def test_project_resolution():
    import pytest
    template = Path(__file__).resolve().parents[2] / "examples" / "video_ltx2_5_i2v_api1_no_audio.json"
    config = VideoWorkflow(workflow=template.read_text(), input_node="395", positive_node="398:376",
                           output_node="75", duration_node="398:362")
    for size in ("640x360", "854x480", "1280x720", "1920x1080", "2560x1408", "2560x1440", "3840x2160"):
        graph = json.loads(_compile_video(config, "Pan", "job", 5001, size)[0])
        scale = graph[graph["398:370"]["inputs"]["images"][0]]
        assert scale["class_type"] == "ImageScale"
        assert (scale["inputs"]["width"], scale["inputs"]["height"]) == tuple(map(int, size.split("x")))
        assert graph["398:362"]["inputs"]["value"] == 6
        for node, axis in zip(("398:372", "398:360"), map(int, size.split("x"))):
            assert graph[node]["inputs"]["value"] == (axis + 63) // 64 * 64
        assert "403" not in graph
    assert "403" in json.loads(_compile_video(config, "Pan", "job")[0])
    for size in ("1080x1920", "853x480", "0x0", "5000x2000"):
        with pytest.raises(ValueError):
            _compile_video(config, "Pan", "job", resolution=size)
    custom = json.loads(config.workflow)
    for key in ("398:372", "398:360"):
        custom[key]["inputs"]["value"] = 512
    config.workflow = json.dumps(custom)
    with pytest.raises(ValueError, match="未绑定"):
        _compile_video(config, "Pan", "job", resolution="1280x720")
    config.width_node, config.height_node = "398:372", "398:360"
    graph = json.loads(_compile_video(config, "Pan", "job", resolution="1280x720")[0])
    assert [graph[k]["inputs"]["value"] for k in (config.width_node, config.height_node)] == [1280, 720]
    config.height_node = config.duration_node
    with pytest.raises(ValueError, match="重复"):
        _compile_video(config, "Pan", "job")
