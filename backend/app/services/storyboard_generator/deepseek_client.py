from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any

import httpx


logger = logging.getLogger(__name__)


@dataclass(slots=True)
class TokenUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    prompt_cache_hit_tokens: int = 0
    prompt_cache_miss_tokens: int = 0

    def add(self, other: TokenUsage) -> None:
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.total_tokens += other.total_tokens
        self.prompt_cache_hit_tokens += other.prompt_cache_hit_tokens
        self.prompt_cache_miss_tokens += other.prompt_cache_miss_tokens

    def to_dict(self) -> dict[str, int]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "prompt_cache_hit_tokens": self.prompt_cache_hit_tokens,
            "prompt_cache_miss_tokens": self.prompt_cache_miss_tokens,
        }


@dataclass(slots=True)
class DeepSeekResponse:
    data: dict[str, Any]
    model: str
    usage: TokenUsage
    elapsed_ms: int


class DeepSeekAPIError(RuntimeError):
    """Raised when the DeepSeek API call fails after retries."""


class DeepSeekCancelledError(DeepSeekAPIError):
    """Raised when a DeepSeek request is cancelled while in flight or backing off."""


def _wait_or_cancel(cancel_event: Any, seconds: float) -> None:
    if cancel_event is None:
        time.sleep(seconds)
        return
    if cancel_event.is_set():
        raise DeepSeekCancelledError("用户已取消生成任务")
    if cancel_event.wait(seconds):
        raise DeepSeekCancelledError("用户已取消生成任务")


class DeepSeekClient:
    """Thin client for the official DeepSeek OpenAI-compatible Chat Completions API."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.deepseek.com",
        timeout_seconds: float = 240.0,
        max_tokens: int = 16384,
        retry_count: int = 2,
    ) -> None:
        key = str(api_key or "").strip()
        if not key:
            raise ValueError("未配置 DeepSeek API Key，请先在 /settings/general 或环境变量 DEEPSEEK_API_KEY 中设置")
        self._api_key = key
        normalized = str(base_url or "https://api.deepseek.com").strip().rstrip("/")
        if normalized.endswith("/chat/completions"):
            self._endpoint = normalized
        elif normalized.endswith("/v1"):
            self._endpoint = f"{normalized}/chat/completions"
        else:
            self._endpoint = f"{normalized}/v1/chat/completions"
        self._timeout = float(timeout_seconds)
        self._max_tokens = int(max_tokens)
        self._retry_count = max(0, int(retry_count))
        self._http_timeout = httpx.Timeout(
            connect=min(30.0, self._timeout),
            read=self._timeout,
            write=min(30.0, self._timeout),
            pool=min(30.0, self._timeout),
        )
        self._client: httpx.Client | None = None

    def _get_client(self) -> httpx.Client:
        if self._client is None or self._client.is_closed:
            self._client = httpx.Client(timeout=self._http_timeout)
        return self._client

    def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            self._client.close()
        self._client = None

    def chat_json(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.7,
        max_tokens: int | None = None,
        stream: bool = True,
        cancel_event: Any = None,
    ) -> DeepSeekResponse:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {"type": "json_object"},
            "max_tokens": max_tokens or self._max_tokens,
            "temperature": temperature,
        }
        if stream:
            payload["stream"] = True
            payload["stream_options"] = {"include_usage": True}

        last_error: Exception | None = None
        current_max_tokens = max_tokens or self._max_tokens
        client = self._get_client()
        for attempt in range(self._retry_count + 1):
            if cancel_event is not None and cancel_event.is_set():
                raise DeepSeekCancelledError("用户已取消生成任务")
            payload["max_tokens"] = current_max_tokens
            started = time.perf_counter()
            retry_backoff: float | None = None
            try:
                if stream:
                    with client.stream("POST", self._endpoint, headers=headers, json=payload) as response:
                        if response.status_code in {429, 500, 502, 503, 504} and attempt < self._retry_count:
                            retry_backoff = min(2.0 ** (attempt + 1), 15.0)
                            logger.warning(
                                "DeepSeek HTTP %s on model=%s (attempt %d/%d), retrying in %.1fs",
                                response.status_code,
                                model,
                                attempt + 1,
                                self._retry_count + 1,
                                retry_backoff,
                            )
                        elif response.status_code >= 400:
                            response.read()
                            detail = _safe_error_excerpt(response.text)
                            raise DeepSeekAPIError(
                                f"DeepSeek 接口返回 HTTP {response.status_code}（model={model}）：{detail}"
                            )
                        else:
                            content_type = (response.headers.get("content-type") or "").lower()
                            if "text/event-stream" in content_type:
                                content, reasoning, finish_reason, resolved_model, usage_raw = _read_sse_response(
                                    response, model=model, cancel_event=cancel_event
                                )
                            else:
                                response.read()
                                content, reasoning, finish_reason, resolved_model, usage_raw = _read_json_response(
                                    response.json(), model=model
                                )
                else:
                    response = client.post(self._endpoint, headers=headers, json=payload)
                    if response.status_code in {429, 500, 502, 503, 504} and attempt < self._retry_count:
                        retry_backoff = min(2.0 ** (attempt + 1), 15.0)
                        logger.warning(
                            "DeepSeek HTTP %s on model=%s (attempt %d/%d), retrying in %.1fs",
                            response.status_code,
                            model,
                            attempt + 1,
                            self._retry_count + 1,
                            retry_backoff,
                        )
                    elif response.status_code >= 400:
                        detail = _safe_error_excerpt(response.text)
                        raise DeepSeekAPIError(
                            f"DeepSeek 接口返回 HTTP {response.status_code}（model={model}）：{detail}"
                        )
                    else:
                        content, reasoning, finish_reason, resolved_model, usage_raw = _read_json_response(
                            response.json(), model=model
                        )

                if retry_backoff is not None:
                    _wait_or_cancel(cancel_event, retry_backoff)
                    continue

                elapsed_ms = int((time.perf_counter() - started) * 1000)

                try:
                    parsed = _parse_json_object(content)
                except ValueError as parse_exc:
                    next_max_tokens = min(current_max_tokens * 2, 65536)
                    if finish_reason == "length" and attempt < self._retry_count and next_max_tokens > current_max_tokens:
                        current_max_tokens = next_max_tokens
                        logger.warning(
                            "DeepSeek output truncated (finish_reason=length, reasoning_chars=%d, content_chars=%d), "
                            "retrying model=%s with max_tokens=%d",
                            len(reasoning),
                            len(content),
                            model,
                            current_max_tokens,
                        )
                        continue
                    excerpt = _safe_error_excerpt(content) if content else "<empty>"
                    detail_msg = (
                        f"{parse_exc}（finish_reason={finish_reason or 'unknown'}, "
                        f"max_tokens={current_max_tokens}, reasoning_chars={len(reasoning)}, "
                        f"content_chars={len(content)}, excerpt={excerpt}）"
                    )
                    if finish_reason == "length" and next_max_tokens <= current_max_tokens:
                        raise DeepSeekAPIError(f"DeepSeek 输出达最大 token 上限仍被截断（model={model}）：{detail_msg}") from parse_exc
                    raise ValueError(detail_msg) from parse_exc

                usage = TokenUsage(
                    prompt_tokens=int(usage_raw.get("prompt_tokens") or 0),
                    completion_tokens=int(usage_raw.get("completion_tokens") or 0),
                    total_tokens=int(usage_raw.get("total_tokens") or 0),
                    prompt_cache_hit_tokens=int(usage_raw.get("prompt_cache_hit_tokens") or 0),
                    prompt_cache_miss_tokens=int(usage_raw.get("prompt_cache_miss_tokens") or 0),
                )
                return DeepSeekResponse(
                    data=parsed,
                    model=resolved_model,
                    usage=usage,
                    elapsed_ms=elapsed_ms,
                )
            except DeepSeekCancelledError:
                raise
            except (httpx.TimeoutException, httpx.TransportError, ValueError, DeepSeekAPIError) as exc:
                last_error = exc
                if attempt < self._retry_count and not isinstance(exc, DeepSeekAPIError):
                    backoff = min(2.0 ** (attempt + 1), 15.0)
                    logger.warning(
                        "DeepSeek request error on model=%s (%s), retrying in %.1fs",
                        model,
                        type(exc).__name__,
                        backoff,
                    )
                    _wait_or_cancel(cancel_event, backoff)
                    continue
                if isinstance(exc, DeepSeekAPIError):
                    raise
                raise DeepSeekAPIError(f"DeepSeek 请求失败（model={model}）：{exc}") from exc

        raise DeepSeekAPIError(f"DeepSeek 请求失败（model={model}）：{last_error}")


def _read_json_response(body: dict[str, Any], *, model: str) -> tuple[str, str, str, str, dict[str, Any]]:
    choices = body.get("choices") or []
    if not choices:
        raise DeepSeekAPIError(f"DeepSeek 响应缺少 choices（model={model}）")
    choice = choices[0]
    finish_reason = str(choice.get("finish_reason") or "")
    message = choice.get("message") or {}
    content = str(message.get("content") or "").strip()
    reasoning = str(message.get("reasoning_content") or "")
    resolved_model = str(body.get("model") or model)
    usage_raw = body.get("usage") if isinstance(body.get("usage"), dict) else {}
    return content, reasoning, finish_reason, resolved_model, usage_raw


def _read_sse_response(
    response: httpx.Response, *, model: str, cancel_event: Any = None
) -> tuple[str, str, str, str, dict[str, Any]]:
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    finish_reason = ""
    resolved_model = model
    usage_raw: dict[str, Any] = {}
    saw_choice = False

    for raw_line in response.iter_lines():
        if cancel_event is not None and cancel_event.is_set():
            raise DeepSeekCancelledError("用户已取消生成任务")
        line = raw_line.strip()
        if not line or line.startswith(":"):
            continue
        if not line.startswith("data:"):
            continue
        data_str = line[5:].strip()
        if not data_str:
            continue
        if data_str == "[DONE]":
            break
        try:
            chunk = json.loads(data_str)
        except json.JSONDecodeError:
            continue
        if not isinstance(chunk, dict):
            continue
        if chunk.get("error"):
            detail = _safe_error_excerpt(json.dumps(chunk["error"], ensure_ascii=False))
            raise DeepSeekAPIError(f"DeepSeek 流式响应返回错误（model={model}）：{detail}")
        if chunk.get("model"):
            resolved_model = str(chunk["model"])
        if isinstance(chunk.get("usage"), dict):
            usage_raw = chunk["usage"]
        choices = chunk.get("choices") or []
        if not choices:
            continue
        saw_choice = True
        choice = choices[0]
        if choice.get("finish_reason"):
            finish_reason = str(choice["finish_reason"])
        delta = choice.get("delta") or choice.get("message") or {}
        if isinstance(delta, dict):
            delta_content = delta.get("content")
            if delta_content:
                content_parts.append(str(delta_content))
            delta_reasoning = delta.get("reasoning_content")
            if delta_reasoning:
                reasoning_parts.append(str(delta_reasoning))

    content = "".join(content_parts).strip()
    reasoning = "".join(reasoning_parts)
    if not saw_choice and not content and not reasoning:
        raise DeepSeekAPIError(f"DeepSeek 响应缺少 choices（model={model}）")
    return content, reasoning, finish_reason, resolved_model, usage_raw


def _parse_json_object(content: str) -> dict[str, Any]:
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("模型未返回合法 JSON 对象")
        parsed = json.loads(text[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("模型返回的 JSON 顶层必须是对象")
    return parsed


def _safe_error_excerpt(raw: str) -> str:
    cleaned = re.sub(r"\s+", " ", raw or "").strip()
    return cleaned[:240]
