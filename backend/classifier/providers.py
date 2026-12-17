"""
Pluggable LLM providers sharing a single structured tool-call schema.

Supported providers (configured via LLM_PROVIDER):
- anthropic: Anthropic Messages API (tool_use)
- gemini: Google Gemini REST API (functionDeclarations / functionCallingConfig)
- ollama: Local Ollama server (auto-discovers available model from /api/tags)
- deepinfra: DeepInfra OpenAI-compatible Chat Completions API (tools / tool_choice)
- fake: Deterministic local provider for offline testing
"""
from __future__ import annotations

import json
import logging
import os
from functools import lru_cache
from typing import Any, Protocol

import anthropic
import httpx
from anthropic.types import MessageParam, ToolChoiceToolParam, ToolParam

logger = logging.getLogger(__name__)

SUPPORTED_PROVIDERS: tuple[str, ...] = (
    "anthropic",
    "gemini",
    "ollama",
    "deepinfra",
    "fake",
)


class LLMUnavailableError(Exception):
    """Raised when the configured LLM provider cannot be reached or lacks credentials."""


class LLMProvider(Protocol):
    """Uniform interface implemented by every LLM backend."""

    name: str

    def invoke_tool(
        self,
        system_prompt: str,
        user_message: str,
        tool_schema: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Invoke the provider with the shared tool schema and return parsed arguments."""


def _openai_tool_payload(tool_schema: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": tool_schema["name"],
            "description": tool_schema["description"],
            "parameters": tool_schema["input_schema"],
        },
    }


def _parse_tool_args(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


# ---------------------------------------------------------------------------
# Anthropic
# ---------------------------------------------------------------------------


@lru_cache(maxsize=4)
def _get_anthropic_client(api_key: str) -> anthropic.Anthropic:
    return anthropic.Anthropic(api_key=api_key)


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, api_key: str | None = None, model: str | None = None) -> None:
        self.api_key = (
            api_key if api_key is not None else os.environ.get("ANTHROPIC_API_KEY", "")
        ).strip()
        self.model = model or os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-6")

    def invoke_tool(
        self,
        system_prompt: str,
        user_message: str,
        tool_schema: dict[str, Any],
    ) -> dict[str, Any] | None:
        if not self.api_key:
            raise LLMUnavailableError("ANTHROPIC_API_KEY is not configured")

        client = _get_anthropic_client(self.api_key)
        tool_param: ToolParam = {
            "name": tool_schema["name"],
            "description": tool_schema["description"],
            "input_schema": tool_schema["input_schema"],
        }
        tool_choice: ToolChoiceToolParam = {"type": "tool", "name": tool_schema["name"]}
        messages: list[MessageParam] = [{"role": "user", "content": user_message}]

        try:
            response = client.messages.create(
                model=self.model,
                max_tokens=1024,
                system=system_prompt,
                tools=[tool_param],
                tool_choice=tool_choice,
                messages=messages,
            )
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
            logger.warning("Anthropic auth/permission error; falling back to ML: %s", exc)
            raise LLMUnavailableError(str(exc)) from exc
        except Exception as exc:
            if "credit" in str(exc).lower():
                logger.warning("Anthropic billing/credit error; falling back to ML: %s", exc)
                raise LLMUnavailableError(str(exc)) from exc
            raise

        for block in response.content:
            if (
                getattr(block, "type", None) == "tool_use"
                and getattr(block, "name", None) == tool_schema["name"]
            ):
                return _parse_tool_args(getattr(block, "input", None))
        return None


# ---------------------------------------------------------------------------
# Google Gemini (REST function calling)
# ---------------------------------------------------------------------------


class GeminiProvider:
    name = "gemini"

    def __init__(self, api_key: str | None = None, model: str | None = None) -> None:
        self.api_key = (
            api_key if api_key is not None else os.environ.get("GEMINI_API_KEY", "")
        ).strip()
        self.model = model or os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")

    def invoke_tool(
        self,
        system_prompt: str,
        user_message: str,
        tool_schema: dict[str, Any],
    ) -> dict[str, Any] | None:
        if not self.api_key:
            raise LLMUnavailableError("GEMINI_API_KEY is not configured")

        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent"
        )
        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_message}]}],
            "tools": [
                {
                    "functionDeclarations": [
                        {
                            "name": tool_schema["name"],
                            "description": tool_schema["description"],
                            "parameters": tool_schema["input_schema"],
                        }
                    ]
                }
            ],
            "toolConfig": {
                "functionCallingConfig": {
                    "mode": "ANY",
                    "allowedFunctionNames": [tool_schema["name"]],
                }
            },
        }

        try:
            resp = httpx.post(url, params={"key": self.api_key}, json=payload, timeout=30.0)
        except httpx.RequestError as exc:
            raise LLMUnavailableError(f"Gemini request failed: {exc}") from exc

        if resp.status_code in (401, 403, 429):
            raise LLMUnavailableError(f"Gemini unavailable (HTTP {resp.status_code})")
        resp.raise_for_status()

        data = resp.json()
        for candidate in data.get("candidates", []):
            for part in candidate.get("content", {}).get("parts", []):
                fn_call = part.get("functionCall")
                if fn_call and fn_call.get("name") == tool_schema["name"]:
                    return _parse_tool_args(fn_call.get("args"))
        return None


# ---------------------------------------------------------------------------
# Ollama (local model auto-discovery via /api/tags + /api/chat tool calling)
# ---------------------------------------------------------------------------


class OllamaProvider:
    name = "ollama"

    def __init__(self, base_url: str | None = None, model: str | None = None) -> None:
        self.base_url = (
            base_url or os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434")
        ).rstrip("/")
        self.model = (
            model if model is not None else os.environ.get("OLLAMA_MODEL", "")
        ).strip()

    def _resolve_model(self) -> str:
        if self.model:
            return self.model
        try:
            resp = httpx.get(f"{self.base_url}/api/tags", timeout=5.0)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise LLMUnavailableError(f"Ollama server unreachable at {self.base_url}: {exc}") from exc

        models = resp.json().get("models", [])
        if not models:
            raise LLMUnavailableError(f"No local Ollama models available at {self.base_url}")
        return str(models[0]["name"])

    def invoke_tool(
        self,
        system_prompt: str,
        user_message: str,
        tool_schema: dict[str, Any],
    ) -> dict[str, Any] | None:
        model_name = self._resolve_model()
        payload = {
            "model": model_name,
            "stream": False,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
            "tools": [_openai_tool_payload(tool_schema)],
        }

        try:
            resp = httpx.post(f"{self.base_url}/api/chat", json=payload, timeout=60.0)
        except httpx.RequestError as exc:
            raise LLMUnavailableError(f"Ollama chat failed: {exc}") from exc

        if resp.status_code >= 500 or resp.status_code == 404:
            raise LLMUnavailableError(f"Ollama unavailable (HTTP {resp.status_code})")
        resp.raise_for_status()

        tool_calls = resp.json().get("message", {}).get("tool_calls") or []
        for tc in tool_calls:
            fn = tc.get("function", {})
            if fn.get("name") == tool_schema["name"]:
                return _parse_tool_args(fn.get("arguments"))
        return None


# ---------------------------------------------------------------------------
# DeepInfra (OpenAI-compatible tool calling)
# ---------------------------------------------------------------------------


class DeepInfraProvider:
    name = "deepinfra"
    endpoint = "https://api.deepinfra.com/v1/openai/chat/completions"

    def __init__(self, api_key: str | None = None, model: str | None = None) -> None:
        self.api_key = (
            api_key if api_key is not None else os.environ.get("DEEPINFRA_API_KEY", "")
        ).strip()
        self.model = model or os.environ.get(
            "DEEPINFRA_MODEL", "meta-llama/Llama-3.3-70B-Instruct"
        )

    def invoke_tool(
        self,
        system_prompt: str,
        user_message: str,
        tool_schema: dict[str, Any],
    ) -> dict[str, Any] | None:
        if not self.api_key:
            raise LLMUnavailableError("DEEPINFRA_API_KEY is not configured")

        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
            "tools": [_openai_tool_payload(tool_schema)],
            "tool_choice": {
                "type": "function",
                "function": {"name": tool_schema["name"]},
            },
        }
        headers = {"Authorization": f"Bearer {self.api_key}"}

        try:
            resp = httpx.post(self.endpoint, headers=headers, json=payload, timeout=30.0)
        except httpx.RequestError as exc:
            raise LLMUnavailableError(f"DeepInfra request failed: {exc}") from exc

        if resp.status_code in (401, 402, 403, 429):
            raise LLMUnavailableError(f"DeepInfra unavailable (HTTP {resp.status_code})")
        resp.raise_for_status()

        choices = resp.json().get("choices", [])
        if not choices:
            return None
        tool_calls = choices[0].get("message", {}).get("tool_calls") or []
        for tc in tool_calls:
            fn = tc.get("function", {})
            if fn.get("name") == tool_schema["name"]:
                return _parse_tool_args(fn.get("arguments"))
        return None


# ---------------------------------------------------------------------------
# Fake provider (deterministic offline provider for tests & evaluation)
# ---------------------------------------------------------------------------

_FAKE_RULES: list[tuple[tuple[str, ...], str, str, float]] = [
    (("ddos", "volumetric", "botnet", "syn flood", "waf"), "ddos_attack", "SEV-1", 0.93),
    (("500", "5xx", "502", "503", "error rate", "crashloop"), "http_500_spike", "SEV-2", 0.88),
    (("availability", "sla", "uptime", "outage", "unreachable"), "availability_drop", "SEV-2", 0.86),
    (("database", "postgres", "mysql", "replication", "deadlock", "connection pool"), "database", "SEV-1", 0.90),
    (("breach", "unauthorized", "cve", "credential", "tls", "ssl", "certificate"), "security", "SEV-1", 0.89),
    (("bgp", "dns", "packet loss", "network", "routing", "connectivity"), "network", "SEV-2", 0.84),
    (("airflow", "dag", "kafka", "etl", "pipeline", "warehouse", "spark"), "data_pipeline", "SEV-3", 0.85),
    (("latency", "slow", "p99", "throughput", "degraded", "response time"), "performance_degradation", "SEV-3", 0.83),
    (("oom", "cpu", "disk", "node", "kubernetes", "host", "memory"), "infrastructure", "SEV-2", 0.82),
    (("region", "failover", "down", "offline", "health check"), "availability", "SEV-1", 0.84),
]


class FakeLLMProvider:
    """Deterministic local provider implementing the exact tool-call schema for tests."""

    name = "fake"

    def __init__(
        self,
        response: dict[str, Any] | None = None,
        error: Exception | None = None,
    ) -> None:
        self._response = response
        self._error = error

    def invoke_tool(
        self,
        system_prompt: str,
        user_message: str,
        tool_schema: dict[str, Any],
    ) -> dict[str, Any] | None:
        if self._error is not None:
            raise self._error
        if self._response is not None:
            return self._response

        text = user_message.lower()
        for keywords, category, severity, confidence in _FAKE_RULES:
            if any(kw in text for kw in keywords):
                return {
                    "category": category,
                    "severity": severity,
                    "confidence": confidence,
                    "recommended_action": f"Follow {category} runbook immediately",
                    "auto_remediation": category
                    in {"http_500_spike", "availability_drop", "performance_degradation"},
                    "escalation_required": severity == "SEV-1",
                    "reasoning": f"FakeProvider matched {category} keywords.",
                }

        return {
            "category": "application",
            "severity": "SEV-3",
            "confidence": 0.45,
            "recommended_action": "Review application logs and APM traces",
            "auto_remediation": False,
            "escalation_required": False,
            "reasoning": "FakeProvider default low-confidence classification.",
        }


def get_provider(provider_name: str | None = None) -> LLMProvider:
    """Resolve an LLMProvider instance from explicit name or LLM_PROVIDER env var."""
    name = (provider_name or os.environ.get("LLM_PROVIDER", "anthropic")).strip().lower()
    if name == "anthropic":
        return AnthropicProvider()
    if name == "gemini":
        return GeminiProvider()
    if name == "ollama":
        return OllamaProvider()
    if name == "deepinfra":
        return DeepInfraProvider()
    if name == "fake":
        return FakeLLMProvider()
    raise ValueError(
        f"Unsupported LLM_PROVIDER={name!r}. Expected one of: {', '.join(SUPPORTED_PROVIDERS)}"
    )
