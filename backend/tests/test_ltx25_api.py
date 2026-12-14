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
