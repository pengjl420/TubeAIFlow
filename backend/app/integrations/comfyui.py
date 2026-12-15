import json
import re
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote

import httpx


MAX_IMAGE_BYTES = 32 * 1024 * 1024
MAX_VIDEO_BYTES = 512 * 1024 * 1024
MAX_WORKFLOW_BYTES = 2 * 1024 * 1024


def output_dependencies(workflow: dict, *outputs: str) -> set[str]:
    visited: set[str] = set()
    pending = list(outputs)
    while pending:
        node = pending.pop()
        if node in visited:
            continue
        visited.add(node)
        for value in workflow[node]["inputs"].values():
            if (isinstance(value, list) and len(value) == 2 and isinstance(value[0], str)
                    and isinstance(value[1], int) and value[0] in workflow):
                pending.append(value[0])
    return visited


def _workflow_path(path: str) -> bool:
    return (0 < len(path) <= 512 and path.lower().endswith(".json")
            and not any(character in "%\\:?#" or ord(character) < 32 for character in path)
            and all(part not in ("", ".", "..") for part in path.split("/")))


def _read_workflow_response(http: httpx.Client, endpoint: str, **kwargs) -> bytes:
    with http.stream("GET", endpoint, **kwargs) as response:
        response.raise_for_status()
        data = bytearray()
        for chunk in response.iter_bytes(65536):
            data.extend(chunk)
            if len(data) > MAX_WORKFLOW_BYTES:
                raise ComfyError("ComfyUI 工作流响应超过 2 MB。")
        return bytes(data)


def list_workflows(http: httpx.Client) -> list[str]:
    try:
        data = _read_workflow_response(http, "/userdata", params={"dir": "workflows", "recurse": "true"})
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            # The same endpoint also returns 404 before the first workflow is saved.
            return []
        raise
    paths = json.loads(data)
    if not isinstance(paths, list):
        raise ComfyError("ComfyUI 返回的工作流列表格式无效。")
    return sorted({path for path in paths if isinstance(path, str) and _workflow_path(path)}, key=str.casefold)


def read_workflow(http: httpx.Client, path: str) -> str:
    if not _workflow_path(path):
        raise ValueError("ComfyUI 工作流路径无效。")
    endpoint = "/userdata/" + quote(f"workflows/{path}", safe="")
    return _read_workflow_response(http, endpoint).decode("utf-8-sig")


class ComfyError(Exception):
    pass


class SubmissionUnknown(ComfyError):
    pass


class SubmissionNotSent(ComfyError):
    pass


class ConnectionError(ComfyError):
    pass


class ExecutionFailed(ComfyError):
    """History confirms the prompt ended without a usable result."""


class RemoteWorkLost(ComfyError):
    pass


def retryable_request(exc: Exception) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in (408, 429) or 500 <= exc.response.status_code < 600
    return isinstance(exc, (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError))


def client(port: int, token: str) -> httpx.Client:
    return httpx.Client(
        base_url=f"http://127.0.0.1:{port}",
        headers={"Authorization": f"Bearer {token}"} if token else {},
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
        raise SubmissionNotSent("未能连接 SSH 隧道，任务尚未提交。") from exc
    except httpx.HTTPError as exc:
        raise SubmissionUnknown("提交响应未收到，将自动核对云端队列和历史。") from exc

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
    raise SubmissionUnknown("未取得有效的云端任务 ID，将自动核对云端队列和历史。")


def cancel_prompt(http: httpx.Client, prompt_id: str) -> bool:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", prompt_id):
        return False
    response = http.post(f"/api/jobs/{prompt_id}/cancel")
    if response.status_code not in (400, 404, 405, 501):
        response.raise_for_status()
        result = response.json()
        if isinstance(result, dict) and isinstance(result.get("cancelled"), bool):
            # The endpoint also returns false for an id that has already finished.
            return True
    # Older instances support removing an individual pending prompt. Their
    # interrupt endpoint can stop another user's running prompt.
    http.post("/queue", json={"delete": [prompt_id]}).raise_for_status()
    response = http.get("/queue")
    response.raise_for_status()
    queue = response.json()
    if not isinstance(queue, dict):
        return False
    for key in ("queue_running", "queue_pending"):
        rows = queue.get(key)
        if not isinstance(rows, list) or any(
            not isinstance(row, list) or len(row) < 2 or row[1] == prompt_id for row in rows
        ):
            return False
    return True


def upload_reference(http: httpx.Client, filename: str, data: bytes) -> str:
    response = http.post("/upload/image", data={"type": "input", "overwrite": "true"},
                         files={"image": (filename, data)}, timeout=90)
    response.raise_for_status()
    try:
        result = response.json()
        if result.get("name") == filename and result.get("subfolder") == "" and result.get("type") == "input":
            return filename
    except (ValueError, AttributeError):
        pass
    raise ComfyError("上传参考图失败。出图任务尚未提交，请检查隧道和 ComfyUI 图片上传接口。")


def prompt_queue_state(http: httpx.Client, prompt_id: str) -> str | None:
    response = http.get("/queue")
    response.raise_for_status()
    queue = response.json()
    if not isinstance(queue, dict):
        raise ValueError("Invalid ComfyUI queue")
    state = None
    for key, label in (("queue_running", "running"), ("queue_pending", "pending")):
        rows = queue.get(key)
        if not isinstance(rows, list) or any(
            not isinstance(row, list) or len(row) < 2 or not isinstance(row[1], str) for row in rows
        ):
            raise ValueError("Invalid ComfyUI queue")
        if state is None and any(row[1] == prompt_id for row in rows):
            state = label
    return state


def find_prompt_by_client_id(http: httpx.Client, client_id: str) -> str | None:
    def matching_ids(rows) -> set[str]:
        return {
            row[1] for row in rows
            if isinstance(row, list) and len(row) >= 4
            and isinstance(row[1], str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", row[1])
            and isinstance(row[3], dict) and row[3].get("client_id") == client_id
        }

    response = http.get("/queue")
    response.raise_for_status()
    queue = response.json()
    if not isinstance(queue, dict) or any(
        not isinstance(queue.get(key), list) for key in ("queue_running", "queue_pending")
    ):
        raise ValueError("Invalid ComfyUI queue")
    matches = matching_ids(queue["queue_running"] + queue["queue_pending"])
    if not matches:
        # A prompt may finish between the queue and history requests.
        response = http.get("/history", params={"max_items": 100})
        response.raise_for_status()
        history = response.json()
        if not isinstance(history, dict):
            raise ValueError("Invalid ComfyUI history")
        matches = matching_ids(
            entry.get("prompt") for entry in history.values() if isinstance(entry, dict)
        ) & history.keys()
    return next(iter(matches)) if len(matches) == 1 else None


def request_running_prompt_cancel(http: httpx.Client, prompt_id: str) -> bool:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", prompt_id):
        return False
    # Never fall back to the global interrupt endpoint during recovery.
    response = http.post(f"/api/jobs/{prompt_id}/cancel")
    if response.status_code in (400, 404, 405, 501):
        return False
    response.raise_for_status()
    result = response.json()
    return isinstance(result, dict) and result.get("cancelled") is True


def _completed_history(http: httpx.Client, prompt_id: str) -> dict | None:
    response = http.get(f"/history/{prompt_id}")
    response.raise_for_status()
    entry = response.json().get(prompt_id)
    if entry is None:
        return None
    status = entry.get("status", {})
    for name, detail in status.get("messages", []):
        if name == "execution_interrupted":
            raise RemoteWorkLost("云端执行已中断。")
        if name == "execution_error":
            if detail.get("node_type") == "LoadImage" and (
                "filenotfound" in str(detail.get("exception_type", "")).lower()
                or "no such file" in str(detail.get("exception_message", "")).lower()
            ):
                raise RemoteWorkLost("云端输入图片已丢失。")
            node = str(detail.get("node_id", ""))
            suffix = f"（节点 {node}）" if re.fullmatch(r"[0-9:]+", node) else ""
            if "outofmemory" in str(detail.get("exception_type", "")).lower():
                raise ExecutionFailed(f"云端 GPU 显存不足{suffix}，请检查实例负载或降低工作流分辨率。")
            raise ExecutionFailed(f"ComfyUI 执行失败{suffix}，请查看云端执行记录。")
    if status.get("status_str") == "error":
        raise ExecutionFailed("ComfyUI 执行失败，请查看云端执行记录。")
    if status.get("completed") is not True:
        return None
    return entry


def completed_outputs(http: httpx.Client, prompt_id: str) -> dict | None:
    entry = _completed_history(http, prompt_id)
    return None if entry is None else entry.get("outputs", {})


def _execution_elapsed_ms(entry: dict) -> int | None:
    timestamps = {
        name: detail.get("timestamp")
        for name, detail in entry["status"].get("messages", [])
        if name in ("execution_start", "execution_success") and isinstance(detail, dict)
    }
    start = timestamps.get("execution_start")
    finish = timestamps.get("execution_success")
    if type(start) is int and type(finish) is int and 0 < start <= finish:
        return finish - start
    return None


def history(http: httpx.Client, prompt_id: str, output_node: str,
            *, video: bool = False) -> tuple[list[dict], int | None] | None:
    entry = _completed_history(http, prompt_id)
    if entry is None:
        return None
    elapsed = _execution_elapsed_ms(entry)
    node = entry.get("outputs", {}).get(output_node, {})
    if video:
        videos = []
        # SaveVideo and VHS expose file records through different history keys.
        for key in ("videos", "gifs", "images"):
            records = node.get(key, [])
            if isinstance(records, list):
                videos.extend(record for record in records if isinstance(record, dict)
                              and isinstance(record.get("filename"), str)
                              and record["filename"].lower().endswith(".mp4"))
        if len(videos) != 1:
            raise ComfyError("正式输出节点必须返回一个 MP4 视频。")
        record = videos[0]
        if record.get("type") != "output" or not isinstance(record.get("subfolder"), str):
            raise ComfyError("正式输出节点返回了无效的视频信息。")
        return [{key: record[key] for key in ("filename", "subfolder", "type")}], elapsed
    images = node.get("images", [])
    if not isinstance(images, list) or not 1 <= len(images) <= 8:
        raise ComfyError("正式输出节点未返回图片，或返回超过 8 张图片。")
    outputs = []
    for image in images:
        if (not isinstance(image, dict) or image.get("type") != "output"
                or not isinstance(image.get("filename"), str) or not image["filename"]
                or not isinstance(image.get("subfolder"), str)):
            raise ComfyError("正式输出节点返回了无效的图片信息。")
        outputs.append({key: image[key] for key in ("filename", "subfolder", "type")})
    return outputs, elapsed


def download(http: httpx.Client, output: dict, check_cancelled: Callable[[], None]) -> bytes:
    buffer = bytearray()
    with http.stream("GET", "/view", params=output) as response:
        response.raise_for_status()
        if not response.headers.get("content-type", "").lower().startswith("image/"):
            raise ComfyError("ComfyUI 下载响应不是图片。")
        for chunk in response.iter_bytes(65536):
            check_cancelled()
            buffer.extend(chunk)
            if len(buffer) > MAX_IMAGE_BYTES:
                raise ComfyError("图片超过 32 MB 下载限制。")
    return bytes(buffer)


def download_video(http: httpx.Client, output: dict, path: Path, check_cancelled: Callable[[], None]) -> None:
    with http.stream("GET", "/view", params=output) as response:
        response.raise_for_status()
        content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type not in ("video/mp4", "application/octet-stream"):
            raise ComfyError("ComfyUI 下载响应不是 MP4 视频。")
        with path.open("wb") as stream:
            size = 0
            for chunk in response.iter_bytes(65536):
                check_cancelled()
                size += len(chunk)
                if size > MAX_VIDEO_BYTES:
                    raise ComfyError("视频超过 512 MB 下载限制。")
                stream.write(chunk)
