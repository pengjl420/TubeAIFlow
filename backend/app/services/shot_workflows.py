import hashlib
import json
import re
import secrets
from uuid import UUID

from pydantic import BaseModel, Field

from app.integrations import comfy_ltx23, comfyui
from app.integrations.comfyui import output_dependencies as _output_dependencies
from app.models.shot_book import ShotBook, ShotFields
from app.models.shot_image import ShotImageConnection
from app.services.video_resolution import configure_resolution
from app.services.shot_references import MAX_REFERENCES


class ImageSampling(BaseModel):
    cfg: float = Field(default=1.0, ge=0, le=100)
    steps: int = Field(default=8, ge=1, le=10000)


class ImageRequest(BaseModel):
    port: int | None = Field(default=None, ge=1024, le=65535)
    request_id: UUID
    workflow: str | None = Field(default=None, max_length=2 * 1024 * 1024)
    positive_node: str = Field(default="", max_length=128)
    negative_node: str = Field(default="", max_length=128)
    output_node: str = Field(default="", max_length=128)
    reference_nodes: list[str] = Field(default_factory=list, max_length=MAX_REFERENCES)
    skip_optional_assets: set[str] = Field(default_factory=set, max_length=256)
    expected_reference_hashes: list[str] | None = Field(default=None, max_length=MAX_REFERENCES)
    generate_video: bool = False
    use_saved_workflow: bool = False
    sampling: ImageSampling | None = None


class ImageNodeMapping(BaseModel):
    positive_node: str = Field(min_length=1, max_length=128)
    negative_node: str = Field(default="", max_length=128)
    output_node: str = Field(min_length=1, max_length=128)
    reference_nodes: list[str] = Field(default_factory=list, max_length=MAX_REFERENCES)


class SavedImageWorkflow(ImageNodeMapping):
    workflow: str = Field(min_length=1, max_length=2 * 1024 * 1024)
    remote_path: str = Field(min_length=1, max_length=512)
    sampling: ImageSampling = Field(default_factory=ImageSampling)


class VideoWorkflow(BaseModel):
    workflow: str = Field(min_length=1, max_length=2 * 1024 * 1024)
    input_node: str = Field(min_length=1, max_length=128)
    positive_node: str = Field(min_length=1, max_length=128)
    output_node: str = Field(min_length=1, max_length=128)
    width_node: str = Field(default="", max_length=128)
    height_node: str = Field(default="", max_length=128)
    duration_node: str = Field(default="", max_length=128)
    remote_path: str = Field(default="", max_length=512)


def _inject(workflow: dict, node_id: str, value: str) -> None:
    node = workflow.get(node_id, {})
    inputs = node.get("inputs", {})
    key = "value" if node.get("class_type") == "PrimitiveStringMultiline" else "text"
    if not isinstance(inputs.get(key), str):
        raise ValueError(f"节点 {node_id} 缺少可映射的字符串字段 {key}。")
    inputs[key] = value


def _parse_workflow(raw: str) -> dict:
    if len(raw.encode("utf-8")) > comfyui.MAX_WORKFLOW_BYTES:
        raise ValueError("API 工作流不能超过 2 MB。")
    try:
        workflow = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise ValueError("工作流 JSON 无法解析。") from exc
    if (not isinstance(workflow, dict) or not workflow or not all(
        isinstance(node, dict) and isinstance(node.get("class_type"), str)
        and isinstance(node.get("inputs"), dict) for node in workflow.values()
    )):
        raise ValueError("请导入 ComfyUI API 格式工作流。")
    return workflow


def _vary_seeds(workflow: dict) -> None:
    for node in workflow.values():
        for key in ("seed", "noise_seed"):
            if type(node["inputs"].get(key)) is int:
                node["inputs"][key] = secrets.randbits(32)


def _is_flux_klein_production(workflow: dict, output: str) -> bool:
    if output != "9" or any(node in workflow for node in ("17", "31", "32", "33", "34", "35")):
        return False
    classes = ("UNETLoader", "CLIPLoader", "VAELoader", "CLIPTextEncode", "CLIPTextEncode",
               "EmptyFlux2LatentImage", "KSampler", "VAEDecode", "SaveImage")
    if any(workflow.get(str(index), {}).get("class_type") != name
           for index, name in enumerate(classes, 1)):
        return False
    sampler = workflow["7"]["inputs"]
    decoder = workflow["8"]["inputs"]
    return (
        workflow["1"]["inputs"].get("unet_name") == "flux3-image-klein-int8-convrot.safetensors"
        and workflow["2"]["inputs"].get("type") == "flux3"
        and sampler.get("model") == ["1", 0]
        and sampler.get("positive") == ["4", 0]
        and sampler.get("negative") == ["5", 0]
        and sampler.get("latent_image") == ["6", 0]
        and decoder.get("samples") == ["7", 0]
        and decoder.get("vae") == ["3", 0]
        and workflow["9"]["inputs"].get("images") == ["8", 0]
    )


def _prepare_flux_klein(workflow: dict, count: int, *, vary_seed: bool) -> list[str]:
    size = workflow["6"]["inputs"]
    if any(type(value) is not int or value < 16 or value % 16
           for value in (size.get("width"), size.get("height"))):
        raise ValueError("FLUX 3 Klein 的宽和高必须为 16 的正整数倍。")
    sampler = workflow["7"]["inputs"]
    steps = sampler.setdefault("steps", 16)
    if type(steps) is not int or not 1 <= steps <= 10000:
        raise ValueError("FLUX 3 Klein 的采样步数必须为 1 至 10000 的整数。")
    cfg = sampler.setdefault("cfg", 1)
    if type(cfg) not in (int, float) or not 0 <= cfg <= 100:
        raise ValueError("FLUX 3 Klein 的 CFG 必须为 0 至 100 的数值。")
    if vary_seed or "seed" not in sampler:
        sampler["seed"] = secrets.randbits(63)
    elif type(sampler["seed"]) is not int or not 0 <= sampler["seed"] < 2**64:
        raise ValueError("FLUX 3 Klein 的种子必须为无符号 64 位整数。")

    nodes = [str(31 + index) for index in range(count)]
    if nodes:
        inputs = {"positive": ["4", 0], "negative": ["5", 0], "vae": ["3", 0],
                  "resolution": "resize", "resolution.megapixels": 1.0}
        for index, node_id in enumerate(nodes):
            # The queue replaces this value with the uploaded filename before submission.
            workflow[node_id] = {"class_type": "LoadImage", "inputs": {"image": ""}}
            inputs[f"images.image{index}"] = [node_id, 0]
        workflow["17"] = {"class_type": "ReferenceMultiLatent", "inputs": inputs}
        sampler.update(positive=["17", 0], negative=["17", 1])
    return nodes


def _compile_video(payload: VideoWorkflow, prompt: str, job_id: str,
                   duration_ms: int | None = None, resolution: str = "") -> tuple[str, bool]:
    workflow = _parse_workflow(payload.workflow)
    if payload.output_node not in workflow:
        raise ValueError("视频正式输出节点不存在。")
    dependencies = _output_dependencies(workflow, payload.output_node)
    loader = workflow.get(payload.input_node, {})
    if (payload.input_node not in dependencies or loader.get("class_type") != "LoadImage"
            or not isinstance(loader["inputs"].get("image"), str)):
        raise ValueError("视频输入须使用接入正式输出的 LoadImage 节点。")
    if payload.positive_node not in dependencies:
        raise ValueError("视频提示词节点须接入正式输出。")
    ltx23 = comfy_ltx23.matches(workflow, payload.output_node)
    if ltx23:
        if (payload.input_node, payload.positive_node, payload.duration_node) != (
            comfy_ltx23.SOURCE_NODE, comfy_ltx23.PROMPT_NODE, "",
        ):
            raise ValueError("LTX 2.3 工作流须选择源图 400 和提示词 303，时长节点留空以自动跟随分镜。")
        comfy_ltx23.configure_video(workflow, duration_ms)
    elif payload.duration_node:
        duration = workflow.get(payload.duration_node, {})
        if (payload.duration_node not in dependencies or duration.get("class_type") != "PrimitiveInt"
                or type(duration["inputs"].get("value")) is not int):
            raise ValueError("时长节点须使用接入正式输出且 value 为整数的 PrimitiveInt（单位为秒）。")
        if duration_ms is not None:
            if duration_ms <= 0:
                raise ValueError("分镜时长须大于零。")
            duration["inputs"]["value"] = (duration_ms + 999) // 1000
    configure_resolution(workflow, dependencies, payload, ltx23, resolution)
    dependencies = _output_dependencies(workflow, payload.output_node)
    _inject(workflow, payload.positive_node, prompt)
    workflow = {node_id: node for node_id, node in workflow.items() if node_id in dependencies}
    output_inputs = workflow[payload.output_node]["inputs"]
    if isinstance(output_inputs.get("filename_prefix"), str):
        output_inputs["filename_prefix"] = f"TubeAiFolw/{job_id}"
    _vary_seeds(workflow)
    return json.dumps(workflow, ensure_ascii=False, allow_nan=False), ltx23


def _remove_unused_optional_references(workflow: dict, mapped: set[str]) -> None:
    unused = {
        node_id for node_id, node in workflow.items()
        if node["class_type"] == "LoadImage" and node_id not in mapped
        and isinstance(node.get("_meta"), dict)
        and node["_meta"].get("tubeaifolw_optional_reference") is True
    }
    if not unused:
        return
    for node in workflow.values():
        inputs = node["inputs"]
        for field, value in list(inputs.items()):
            if (not isinstance(value, list) or len(value) != 2
                    or not isinstance(value[0], str) or value[0] not in unused):
                continue
            if (node["class_type"] not in {"ReferenceMultiLatent", "TextGenerateV2"}
                    or not re.fullmatch(r"images\.image[0-9]+", field) or value[1] != 0):
                raise ValueError(f"可选参考图节点 {value[0]} 必须连接到受支持的可选图片输入。")
            del inputs[field]
    for node_id in unused:
        del workflow[node_id]


def compile_workflow(payload: ImageRequest, book: ShotBook, fields: ShotFields, job_id: str,
                     references: list[dict], *, vary_seed: bool = False) -> tuple[str, str, str]:
    raw = payload.workflow
    if raw is None:
        raise ValueError("请先为云端连接保存图片工作流。")
    workflow = _parse_workflow(raw)
    positive, negative, output = payload.positive_node, payload.negative_node, payload.output_node
    production = _is_flux_klein_production(workflow, output or "9")
    if production:
        if positive not in {"", "4"} or negative not in {"", "5"} or any(payload.reference_nodes):
            raise ValueError("FLUX 3 Klein 生产工作流自动分配参考图，正向节点为 4，负向节点为 5。")
        positive, negative, output = "4", "5", "9"
    if not positive or positive == negative or output not in workflow:
        raise ValueError("请填写正向文本节点和正式输出节点，正负向节点须不同。")
    positive_text = "\n\n".join(filter(None, (book.style_prompt, fields.image_prompt)))
    negative_text = "\n\n".join(filter(None, (book.style_negative_prompt, fields.negative_prompt)))
    nodes = payload.reference_nodes[:len(references)]
    if production:
        if len(references) > MAX_REFERENCES:
            raise ValueError(f"FLUX 3 Klein 最多使用 {MAX_REFERENCES} 张参考图。")
        nodes = _prepare_flux_klein(workflow, len(references), vary_seed=vary_seed)
        sampler = workflow["7"]["inputs"]
        if payload.sampling is not None:
            sampler.update(payload.sampling.model_dump())
        elif negative_text.strip() and sampler["cfg"] == 1:
            sampler["cfg"] = 1.5
    elif vary_seed:
        _vary_seeds(workflow)
    mapped = {node for node in nodes if node}
    if references:
        if len(mapped) != sum(bool(node) for node in nodes):
            raise ValueError("请为每张参考图填写不同的 LoadImage 节点 ID。")
        if mapped and not mapped.issubset(_output_dependencies(workflow, output)):
            raise ValueError("参考图 LoadImage 节点必须接入正式输出工作流。")
        for index, reference in enumerate(references):
            node = nodes[index] if index < len(nodes) else ""
            label = f"{reference['display_name']} · {reference['variant_key']}"
            if node:
                loader = workflow[node]
                if loader.get("class_type") != "LoadImage" or not isinstance(loader["inputs"].get("image"), str):
                    raise ValueError(f"参考图节点 {node} 必须是带图片字段的 LoadImage。")
                reference["node"] = node
                positive_text += f"\n参考图 {index + 1} {label}。{reference['usage_note']}"
            else:
                guidance = "\n".join(filter(None, (reference["description"], reference["usage_note"])))
                positive_text += f"\n参考资产 {label}。{guidance}"
    _inject(workflow, positive, positive_text)
    if negative:
        _inject(workflow, negative, negative_text)
    _remove_unused_optional_references(workflow, mapped)
    output_inputs = workflow[output]["inputs"]
    if isinstance(output_inputs.get("filename_prefix"), str):
        output_inputs["filename_prefix"] = f"TubeAiFolw/{job_id}"
    if payload.use_saved_workflow:
        required_nodes = _output_dependencies(workflow, output)
        workflow = {node_id: node for node_id, node in workflow.items() if node_id in required_nodes}
    return json.dumps(workflow, ensure_ascii=False, allow_nan=False), output, hashlib.sha256(raw.encode()).hexdigest()


def _resolve_image_workflow(payload: ImageRequest, connection: ShotImageConnection) -> ImageRequest:
    if payload.workflow is not None:
        return payload
    if not connection.image_workflow_json:
        raise ValueError("请先为云端连接保存图片工作流。")
    spec = SavedImageWorkflow.model_validate_json(connection.image_workflow_json)
    return payload.model_copy(update={
        **spec.model_dump(exclude={"remote_path", "sampling"}),
        "sampling": spec.sampling,
        "use_saved_workflow": True,
    })
