"""Only combine the known FLUX.3 Klein graph. Keep all saved snapshots untouched."""
from copy import deepcopy

NODE = "TubeAiFolwFluxPairV1"
SHARED = {"1", "2", "3", "6"}
BASE = dict(enumerate(("UNETLoader", "CLIPLoader", "VAELoader", "CLIPTextEncode", "CLIPTextEncode",
                       "EmptyFlux2LatentImage", "KSampler", "VAEDecode", "SaveImage"), 1))


def signature(graph):
    try:
        types = {k: v["class_type"] for k, v in graph.items()}
        expected = {str(k): v for k, v in BASE.items()}
        refs = [k for k, v in types.items() if v == "LoadImage"]
        inputs = {k: v["inputs"] for k, v in graph.items()}
        pos, neg = ["4", 0], ["5", 0]
        if refs:
            expected.update({str(31 + i): "LoadImage" for i in range(len(refs))})
            expected["17"] = "ReferenceMultiLatent"
            ref = inputs["17"]
            if (ref["positive"] != pos or ref["negative"] != neg or ref["vae"] != ["3", 0]
                    or any(ref[f"images.image{i}"] != [str(31+i), 0] for i in range(len(refs)))):
                return None
            pos, neg = ["17", 0], ["17", 1]
        sampler = inputs["7"]
        if (types != expected or inputs["1"]["unet_name"] != "flux3-image-klein-int8-convrot.safetensors"
                or inputs["2"]["type"] != "flux3" or inputs["6"]["batch_size"] != 1
                or inputs["4"]["clip"] != ["2", 0] or inputs["5"]["clip"] != ["2", 0]
                or inputs["8"] != {"samples": ["7", 0], "vae": ["3", 0]}
                or inputs["9"]["images"] != ["8", 0]
                or sampler != dict(model=["1", 0], positive=pos, negative=neg, latent_image=["6", 0],
                                   seed=sampler["seed"], steps=sampler["steps"], cfg=1,
                                   sampler_name="euler", scheduler="simple", denoise=1)):
            return None
        return {k: inputs[k] for k in SHARED}, sampler["steps"], inputs.get("17")
    except (KeyError, TypeError, AttributeError):
        return None


def node_name(width):
    if not 2 <= width <= 8:
        raise ValueError("FLUX 批量须为 2 至 8 张")
    return NODE if width == 2 else f"TubeAiFolwFluxBatchV2x{width}"


def output_node(slot):
    return str(9 + slot * 100)


def combine(first, *others):
    node_type = node_name(1 + len(others))
    key = signature(first)
    if key is None or any(key != signature(g) for g in others):
        raise ValueError("分镜工作流无法合批")
    graph = {}
    pair = {"model": ["1", 0], "latent": ["6", 0], "steps": key[1]}
    for slot, src in enumerate((first, *others)):
        ids = {k: k if k in SHARED or k == "7" else str(int(k) + slot * 100) for k in src}
        for k, node in deepcopy(src).items():
            inputs = node["inputs"]
            for name, value in inputs.items():
                if isinstance(value, list):
                    value[0] = ids[value[0]]
            if k == "7":
                for name in ("positive", "negative", "seed"):
                    pair[name + "_" + "abcdefgh"[slot]] = inputs[name]
                continue
            if k == "8":
                inputs["samples"][1] = slot
            graph[ids[k]] = node
    graph["7"] = {"class_type": node_type, "inputs": pair}
    return graph
