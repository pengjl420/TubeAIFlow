"""Compatibility for the LTX 2.3 unified one-to-five-reference API graph."""

from app.integrations.comfyui import output_dependencies

OUTPUT_NODE = "75"
SOURCE_NODE = "400"
PROMPT_NODE = "303"
REFERENCE_NODES = ("401", "402", "403", "404")

# Keep the two stages' guide routing together. Each guide emits positive,
# negative and latent, while the first-frame anchor emits only latent.
STAGES = (
    ("304", "296", ("441", "442", "443", "444"), ("314", "284"), "283"),
    ("284", "288", ("451", "452", "453", "454"), ("282", "470"), "308"),
)


def _guide_links(conditioning: str, anchor: str, active_guides: tuple[str, ...]) -> dict:
    if active_guides:
        conditioning = active_guides[-1]
        latent = [conditioning, 2]
    else:
        latent = [anchor, 0]
    return {"positive": [conditioning, 0], "negative": [conditioning, 1], "latent": latent}


def _stage_outputs(conditioning: str, anchor: str, guides: tuple[str, ...],
                   consumers: tuple[str, str], sampler: str) -> dict:
    links = _guide_links(conditioning, anchor, guides)
    return {
        **{node: {field: links[field] for field in ("positive", "negative")} for node in consumers},
        sampler: {"latent_image": links["latent"]},
    }


def matches(workflow: dict, output: str) -> bool:
    if output != OUTPUT_NODE:
        return False
    expected = {
        "75": ("SaveVideo", {"video": ["310", 0]}),
        "310": ("CreateVideo", {"images": ["471", 0], "fps": 25}),
        "471": ("ImageScale", {"image": ["315", 0]}),
        "315": ("VAEDecodeTiled", {"samples": ["470", 2]}),
        "295": ("EmptyLTXVLatentVideo", {"length": 121}),
        "303": ("CLIPTextEncode", {}),
        "304": ("LTXVConditioning", {"positive": ["303", 0], "negative": ["313", 0], "frame_rate": 25}),
        "296": ("LTXVImgToVideoInplace", {"image": ["410", 0], "latent": ["295", 0]}),
        "287": ("LTXVLatentUpsampler", {"samples": ["284", 2]}),
        "288": ("LTXVImgToVideoInplace", {"image": ["410", 0], "latent": ["287", 0]}),
    }
    for index, loader in enumerate((SOURCE_NODE, *REFERENCE_NODES)):
        scale, preprocess = str(420 + index), str(410 + index)
        expected[loader] = ("LoadImage", {})
        expected[scale] = ("ImageScale", {"image": [loader, 0]})
        expected[preprocess] = ("LTXVPreprocess", {"image": [scale, 0]})
    for conditioning, anchor, guides, consumers, sampler in STAGES:
        for index, guide in enumerate(guides):
            expected[guide] = ("LTXVAddGuide", {
                **_guide_links(conditioning, anchor, guides[:index]), "image": [str(411 + index), 0],
            })
        outputs = _stage_outputs(conditioning, anchor, guides, consumers, sampler)
        expected[consumers[0]] = ("CFGGuider", outputs[consumers[0]])
        expected[consumers[1]] = ("LTXVCropGuides", {**outputs[consumers[1]], "latent": [sampler, 0]})
        expected[sampler] = ("SamplerCustomAdvanced", {**outputs[sampler], "guider": [consumers[0], 0]})
    return all(
        workflow.get(node_id, {}).get("class_type") == node_class
        and all(workflow[node_id]["inputs"].get(field) == value for field, value in inputs.items())
        for node_id, (node_class, inputs) in expected.items()
    ) and all(isinstance(workflow[node]["inputs"].get("image"), str) for node in (SOURCE_NODE, *REFERENCE_NODES))


def configure_video(workflow: dict, duration_ms: int | None) -> None:
    if duration_ms is not None:
        if duration_ms <= 0:
            raise ValueError("分镜时长须大于零。")
        # Use the smallest supported 8n+1 length that covers the shot at 25 fps.
        requested_frames = (duration_ms * 25 + 999) // 1000
        frames = max(9, 1 + 8 * ((requested_frames + 6) // 8))
        workflow["295"]["inputs"]["length"] = frames
    output = workflow[OUTPUT_NODE]["inputs"]
    output.update(format="mp4", codec="h264")
    if "format.codec" in output:
        output["format.codec"] = "h264"


def bind_references(workflow: dict, count: int) -> dict:
    last_frame = workflow["295"]["inputs"]["length"] - 1
    for conditioning, anchor, guides, consumers, sampler in STAGES:
        active = guides[:count]
        for index, guide in enumerate(active):
            workflow[guide]["inputs"]["frame_idx"] = (
                (last_frame * (32, 64, 88)[index] + 60) // 120 if index < 3 else -1
            )
        for node, links in _stage_outputs(conditioning, anchor, active, consumers, sampler).items():
            workflow[node]["inputs"].update(links)
    dependencies = output_dependencies(workflow, OUTPUT_NODE)
    return {node: value for node, value in workflow.items() if node in dependencies}
