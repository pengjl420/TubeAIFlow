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

    def chat_json(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.7,
        max_tokens: int | None = None,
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

        last_error: Exception | None = None
        current_max_tokens = max_tokens or self._max_tokens
        for attempt in range(self._retry_count + 1):
            payload["max_tokens"] = current_max_tokens
            started = time.perf_counter()
            try:
                with httpx.Client(timeout=self._timeout) as client:
                    response = client.post(self._endpoint, headers=headers, json=payload)
                elapsed_ms = int((time.perf_counter() - started) * 1000)

                if response.status_code in {429, 500, 502, 503, 504} and attempt < self._retry_count:
                    backoff = min(2.0 ** (attempt + 1), 15.0)
                    logger.warning(
                        "DeepSeek HTTP %s on model=%s (attempt %d/%d), retrying in %.1fs",
                        response.status_code,
                        model,
                        attempt + 1,
                        self._retry_count + 1,
                        backoff,
                    )
                    time.sleep(backoff)
                    continue

                if response.status_code >= 400:
                    detail = _safe_error_excerpt(response.text)
                    raise DeepSeekAPIError(
                        f"DeepSeek 接口返回 HTTP {response.status_code}（model={model}）：{detail}"
                    )

                body = response.json()
                choices = body.get("choices") or []
                if not choices:
                    raise DeepSeekAPIError(f"DeepSeek 响应缺少 choices（model={model}）")
                choice = choices[0]
                finish_reason = str(choice.get("finish_reason") or "")
                message = choice.get("message") or {}
                content = str(message.get("content") or "").strip()
                reasoning = str(message.get("reasoning_content") or "")

                try:
                    parsed = _parse_json_object(content)
                except ValueError as parse_exc:
                    next_max_tokens = min(current_max_tokens * 2, 32768)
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
                    raise ValueError(
                        f"{parse_exc}（finish_reason={finish_reason or 'unknown'}, "
                        f"max_tokens={current_max_tokens}, reasoning_chars={len(reasoning)}, "
                        f"content_chars={len(content)}, excerpt={excerpt}）"
                    ) from parse_exc

                usage_raw = body.get("usage") or {}
                usage = TokenUsage(
                    prompt_tokens=int(usage_raw.get("prompt_tokens") or 0),
                    completion_tokens=int(usage_raw.get("completion_tokens") or 0),
                    total_tokens=int(usage_raw.get("total_tokens") or 0),
                    prompt_cache_hit_tokens=int(usage_raw.get("prompt_cache_hit_tokens") or 0),
                    prompt_cache_miss_tokens=int(usage_raw.get("prompt_cache_miss_tokens") or 0),
                )
                return DeepSeekResponse(
                    data=parsed,
                    model=str(body.get("model") or model),
                    usage=usage,
                    elapsed_ms=elapsed_ms,
                )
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
                    time.sleep(backoff)
                    continue
                if isinstance(exc, DeepSeekAPIError):
                    raise
                raise DeepSeekAPIError(f"DeepSeek 请求失败（model={model}）：{exc}") from exc

        raise DeepSeekAPIError(f"DeepSeek 请求失败（model={model}）：{last_error}")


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
