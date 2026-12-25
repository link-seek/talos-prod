#!/usr/bin/env python3
"""OpenAI-compatible chat client（stdlib only，指向 LiteLLM 网关）。

只做一件事：发 messages，拿回 message（可能带 tool_calls）。
不重试、不流式、不留日志，避免把集群数据写到奇怪的地方。
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
import uuid

SESSION_ID = os.environ.get("OPENCODE_SESSION_ID") or str(uuid.uuid4())


class LLMError(Exception):
    pass


def chat(
    messages: list[dict],
    tools: list[dict] | None = None,
    *,
    model: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    timeout: int = 180,
) -> dict:
    base = (
        base_url
        or os.environ.get("LITELLM_BASE_URL")
        or os.environ.get("OPENAI_BASE_URL")
        or os.environ.get("OPENCODE_BASE_URL")
        or ("https://opencode.ai/inference/go/openai/v1" if os.environ.get("OPENCODE_API_KEY") else None)
    )
    key = (
        api_key
        or os.environ.get("LITELLM_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or os.environ.get("OPENCODE_API_KEY")
    )
    if not base:
        raise LLMError("缺少 LITELLM_BASE_URL / OPENAI_BASE_URL / OPENCODE_API_KEY")
    if not key:
        raise LLMError("缺少 LITELLM_API_KEY / OPENAI_API_KEY / OPENCODE_API_KEY")

    default_model = "deepseek-v4.1-flash-eco"
    model_name = model or os.environ.get("AGENT_MODEL") or default_model
    # OpenCode CLI 用 opencode-go/<id>；Go API 要原生 <id>。
    if os.environ.get("OPENCODE_API_KEY") and not os.environ.get("LITELLM_BASE_URL"):
        if model_name.startswith("opencode-go/"):
            model_name = model_name.split("/", 1)[1]
    payload = {
        "model": model_name,
        "messages": messages,
        "temperature": 0,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"

    req = urllib.request.Request(
        base.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
            "x-api-key": key,
            "x-opencode-session": SESSION_ID,
            "User-Agent": os.environ.get("LLM_USER_AGENT", "opencode-aiops/0.1"),
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:800]
        raise LLMError(f"LLM HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise LLMError(f"LLM 连接失败: {exc.reason}") from exc

    try:
        return data["choices"][0]["message"]
    except (KeyError, IndexError) as exc:
        raise LLMError(f"LLM 响应格式异常: {str(data)[:500]}") from exc
