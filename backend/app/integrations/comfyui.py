import re

import httpx


MAX_IMAGE_BYTES = 32 * 1024 * 1024


class ComfyError(Exception):
    pass


class SubmissionUnknown(ComfyError):
    pass


class ConnectionError(ComfyError):
    pass


def client(port: int, token: str) -> httpx.Client:
    return httpx.Client(
        base_url=f"http://127.0.0.1:{port}",
        headers={"Authorization": f"Bearer {token}"},
        timeout=httpx.Timeout(12, connect=3),
        follow_redirects=False,
        trust_env=False,
    )


def health(http: httpx.Client) -> dict:
    response = http.get("/system_stats")
    if response.status_code in (401, 403):
        raise ConnectionError("ComfyUI 拒绝认证，请检查 Bearer Token。")
    response.raise_for_status()
    info = response.json()
    if not isinstance(info, dict) or not isinstance(info.get("devices"), list):
        raise ComfyError("隧道端口未返回有效的 ComfyUI 系统信息。")
    return info


def submit(http: httpx.Client, workflow: dict, job_id: str) -> str:
    try:
        response = http.post("/prompt", json={"prompt": workflow, "client_id": job_id})
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        raise ComfyError("未能连接 SSH 隧道，任务尚未提交。") from exc
    except httpx.HTTPError as exc:
        raise SubmissionUnknown("提交响应未收到，请先核对云端队列。") from exc

    if response.status_code in (401, 403):
        raise ComfyError("ComfyUI 拒绝认证，请检查 Bearer Token。")
    if response.status_code == 400:
        try:
            nodes = response.json().get("node_errors", {})
        except (ValueError, AttributeError):
            nodes = {}
        ids = [key for key in nodes if re.fullmatch(r"[0-9:]+", key)] if isinstance(nodes, dict) else []
        suffix = f"（节点 {', '.join(ids[:10])}）" if ids else ""
        raise ComfyError(f"ComfyUI 拒绝了工作流{suffix}，请检查节点配置和模型。")
    try:
        response.raise_for_status()
        prompt_id = response.json().get("prompt_id", "")
        if isinstance(prompt_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", prompt_id):
            return prompt_id
    except (httpx.HTTPError, ValueError, AttributeError):
        pass
    raise SubmissionUnknown("未取得有效的云端任务 ID，请先核对云端队列。")


def history(http: httpx.Client, prompt_id: str, output_node: str) -> list[dict] | None:
    response = http.get(f"/history/{prompt_id}")
    response.raise_for_status()
    entry = response.json().get(prompt_id)
    if entry is None:
        return None
    status = entry.get("status", {})
    for name, detail in status.get("messages", []):
        if name == "execution_interrupted":
            raise ComfyError("云端执行已中断。")
        if name == "execution_error":
            node = str(detail.get("node_id", ""))
            suffix = f"（节点 {node}）" if re.fullmatch(r"[0-9:]+", node) else ""
            if "outofmemory" in str(detail.get("exception_type", "")).lower():
                raise ComfyError(f"云端 GPU 显存不足{suffix}，请检查实例负载或降低工作流分辨率。")
            raise ComfyError(f"ComfyUI 执行失败{suffix}，请查看云端执行记录。")
    if status.get("status_str") == "error":
        raise ComfyError("ComfyUI 执行失败，请查看云端执行记录。")
    if status.get("completed") is not True:
        return None
    images = entry.get("outputs", {}).get(output_node, {}).get("images", [])
    if not isinstance(images, list) or not 1 <= len(images) <= 8:
        raise ComfyError("正式输出节点未返回图片，或返回超过 8 张图片。")
    outputs = []
    for image in images:
        if (not isinstance(image, dict) or image.get("type") != "output"
                or not isinstance(image.get("filename"), str) or not image["filename"]
                or not isinstance(image.get("subfolder"), str)):
            raise ComfyError("正式输出节点返回了无效的图片信息。")
        outputs.append({key: image[key] for key in ("filename", "subfolder", "type")})
    return outputs


def download(http: httpx.Client, output: dict) -> bytes:
    buffer = bytearray()
    with http.stream("GET", "/view", params=output) as response:
        response.raise_for_status()
        if not response.headers.get("content-type", "").lower().startswith("image/"):
            raise ComfyError("ComfyUI 下载响应不是图片。")
        for chunk in response.iter_bytes(65536):
            buffer.extend(chunk)
            if len(buffer) > MAX_IMAGE_BYTES:
                raise ComfyError("图片超过 32 MB 下载限制。")
    return bytes(buffer)
