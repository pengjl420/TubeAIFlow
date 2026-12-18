import re

DEFAULT_VIDEO_RESOLUTION = "1280x720"


def parse_resolution(value: str) -> tuple[int, int] | None:
    if value == "":
        return None
    if re.fullmatch(r"[1-9][0-9]{2,3}x[1-9][0-9]{2,3}", value):
        width, height = map(int, value.split("x"))
        if 128 <= height < width <= 4096 and width % 2 == height % 2 == 0:
            return width, height
    raise ValueError("请使用横屏偶数尺寸，宽度大于高度，宽高均在 128 到 4096 像素之间。")


def _ltx25_template(graph, dependencies, spec):
    expected = {
        "75": ("SaveVideo", {"video": ["398:370", 0]}),
        "398:370": ("CreateVideo", {"images": ["398:374", 0]}),
        "398:374": ("VAEDecodeTiled", {}),
        "398:351": ("ResizeImageMaskNode", {"input": ["395", 0]}),
        "398:356": ("EmptyLTXVLatentVideo", {"width": ["398:353", 1], "height": ["398:355", 1]}),
        "398:348": ("LTXVLatentUpsampler", {}),
        "398:353": ("ComfyMathExpression", {"expression": "a/2", "values.a": ["398:372", 0]}),
        "398:355": ("ComfyMathExpression", {"expression": "a/2", "values.a": ["398:360", 0]}),
        "398:372": ("PrimitiveInt", {"value": ["403", 0]}),
        "398:360": ("PrimitiveInt", {"value": ["403", 1]}),
        "403": ("ResolutionSelector", {}),
    }
    return spec.output_node == "75" and spec.input_node == "395" and all(
        key in dependencies and graph[key]["class_type"] == kind
        and all(graph[key]["inputs"].get(k) == v for k, v in fields.items())
        for key, (kind, fields) in expected.items()
    )


def configure_resolution(graph, dependencies, spec, ltx23, resolution):
    size = parse_resolution(resolution)
    nodes = (spec.width_node, spec.height_node)
    if any(nodes):
        if not all(nodes) or nodes[0] == nodes[1] or spec.duration_node in nodes:
            raise ValueError("请同时配置宽高节点，且宽、高、时长节点不能重复。")
        for index, key in enumerate(nodes):
            if (key not in dependencies or graph[key]["class_type"] != "PrimitiveInt"
                    or type(graph[key]["inputs"].get("value")) is not int):
                raise ValueError("宽高节点须使用接入正式输出的整数 PrimitiveInt。")
            if size:
                graph[key]["inputs"]["value"] = size[index]
        return
    if not size:
        return
    width, height = size
    # LTX uses a 32-pixel latent grid followed by 2x upsampling.
    w, h = ((axis + 63) // 64 * 64 for axis in size)
    if ltx23:
        graph["295"]["inputs"].update(width=w // 2, height=h // 2)
        for key in range(420, 425):
            graph[str(key)]["inputs"].update(width=w, height=h)
        graph["471"]["inputs"].update(width=width, height=height, crop="center")
    elif _ltx25_template(graph, dependencies, spec):
        graph["398:372"]["inputs"]["value"] = w
        graph["398:360"]["inputs"]["value"] = h
        graph["398:351"]["inputs"]["resize_type.longer_size"] = w
        key = str(max((int(k) for k in graph if k.isdecimal() and len(k) < 10), default=0) + 1)
        while key in graph:
            key = str(int(key) + 1)
        graph[key] = {"class_type": "ImageScale", "inputs": {
            "image": ["398:374", 0], "width": width, "height": height,
            "upscale_method": "lanczos", "crop": "center",
        }}
        graph["398:370"]["inputs"]["images"] = [key, 0]
    else:
        raise ValueError("此工作流未绑定宽高节点，请在云 GPU 设置中绑定，或将项目分辨率改为跟随工作流。")
