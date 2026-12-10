"""Shared LLM provider adapters and cross-agent request/time budget."""
from __future__ import annotations

import asyncio
import json
import os
import time
from urllib.parse import urlparse

from smart_home_energy.core.config import HemsSettings


class ProviderUnavailable(RuntimeError):
    pass


class ProviderConfigurationError(RuntimeError):
    pass


PLACEHOLDER_REPLIES = frozenset({
    "具體問題",
    "問題",
    "給使用者的結果",
    "結果",
    "簡短摘要",
    "說明",
    "具體繁體中文回答內容",
    "目前掃地機器人狀態說明",
    "目前電風扇狀態說明",
    "目前電視狀態說明",
    "目前窗簾狀態與排程說明",
    "目前窗簾狀態說明",
    "目前燈泡狀態說明",
})


def validate_agent_reply_text(value: object) -> str:
    """Validate model ask/finish text and reject blank or echoed prompt placeholders."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("結果不可為空白")
    cleaned = value.strip()
    if cleaned in PLACEHOLDER_REPLIES or (cleaned.startswith("<") and cleaned.endswith(">")):
        raise ValueError("請回傳具體的繁體中文內容，不可直接回傳範例佔位文字")
    return value


class SDKProvider:
    def __init__(self, name: str, base_url: str, api_key: str, model: str):
        self.name, self.base_url, self.api_key, self.model = name, base_url, api_key, model

    async def complete(self, messages: list[dict], timeout: float) -> str:
        try:
            from openai import AsyncOpenAI, APIConnectionError, APITimeoutError, APIStatusError
        except ImportError:
            raise ProviderConfigurationError("尚未安裝 OpenAI SDK，請執行 pip install -e .") from None
        try:
            async with AsyncOpenAI(base_url=self.base_url, api_key=self.api_key, max_retries=0, timeout=timeout) as client:
                response = await client.chat.completions.create(
                    model=self.model,
                    messages=messages,
                    response_format={"type": "json_object"},
                )
                if not response.choices or not response.choices[0].message.content:
                    raise ProviderUnavailable(f"{self.name} 回傳空白內容")
                return response.choices[0].message.content
        except (APIConnectionError, APITimeoutError):
            raise ProviderUnavailable(f"{self.name} 連線失敗或逾時") from None
        except APIStatusError as error:
            # Never persist error bodies/headers, which may include credentials.
            if error.status_code in {408, 409, 429} or error.status_code >= 500:
                raise ProviderUnavailable(f"{self.name} HTTP {error.status_code}") from None
            raise ProviderConfigurationError(f"{self.name} HTTP {error.status_code}：請檢查設定／授權") from None


def configured_providers() -> list[SDKProvider]:
    providers = []
    for name, keys in (
        ("vllm", ("VLLM_BASE_URL", "VLLM_API_KEY", "VLLM_MODEL")),
        ("azure", ("AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_API_KEY", "AZURE_OPENAI_DEPLOYMENT")),
    ):
        url, key, model = (os.getenv(k, "").strip() for k in keys)
        if not any((url, key, model)):
            continue
        if not url or not model or (name == "azure" and not key):
            raise ProviderConfigurationError(f"{name} 設定不完整；請填妥連線欄位或全部留白")
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ProviderConfigurationError(f"{name} URL 格式不合法")
        if name == "azure":
            if parsed.scheme != "https":
                raise ProviderConfigurationError("Azure Endpoint 必須使用 HTTPS")
            url = url.rstrip("/")
            if not url.endswith("/openai/v1"):
                url += "/openai/v1"
        elif not url.rstrip("/").endswith("/v1"):
            raise ProviderConfigurationError("VLLM_BASE_URL 必須包含 /v1")
        providers.append(SDKProvider(name, url.rstrip("/") + "/", key or "not-required", model))
    return providers


class SharedBudget:
    def __init__(self, hems, providers, monotonic=time.monotonic):
        self.hems, self.providers, self.monotonic = hems, providers, monotonic
        self.started, self.count, self.index = monotonic(), 0, 0

    async def complete(self, messages, repo, run_id):
        while self.providers:
            remaining = self.hems.agent_seconds - (self.monotonic() - self.started)
            if self.count >= self.hems.agent_requests or remaining <= 0:
                raise ProviderUnavailable("家庭工作已達共用模型預算，請使用各設備表單")
            provider = self.providers[self.index]
            self.count += 1
            timeout = min(self.hems.request_seconds, remaining)
            try:
                reply = await asyncio.wait_for(provider.complete(messages, timeout), timeout=timeout)
                if self.monotonic() - self.started >= self.hems.agent_seconds:
                    raise ProviderUnavailable("家庭工作已達總時間上限，未執行回覆中的工具")
                return reply
            except (ProviderUnavailable, TimeoutError) as error:
                repo.log_tool(run_id, {"provider": provider.name, "attempt": self.count,
                                       "error": str(error) if isinstance(error, ProviderUnavailable) else "模型逾時"})
                if self.index + 1 == len(self.providers):
                    raise ProviderUnavailable("模型服務不可用，請使用表單") from None
                self.index += 1
        raise ProviderUnavailable("未設定模型服務，請使用表單")
