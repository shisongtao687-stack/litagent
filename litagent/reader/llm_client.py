from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any

from ..sources.http_client import request_bytes


@dataclass
class LLMConfig:
    provider: str  # openai | gemini | anthropic
    model: str
    api_key: str
    base_url: str = ""
    temperature: float = 0.2
    timeout: int = 120


def resolve_llm_config(
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
) -> LLMConfig:
    """Resolve LLM credentials from CLI args or environment variables."""
    chosen_provider = (provider or os.environ.get("LITAGENT_PROVIDER", "")).strip().lower()
    env_model = os.environ.get("LITAGENT_MODEL", "").strip()

    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip() or os.environ.get("GOOGLE_API_KEY", "").strip()
    anthropic_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()

    if not chosen_provider:
        if openai_key:
            chosen_provider = "openai"
        elif gemini_key:
            chosen_provider = "gemini"
        elif anthropic_key:
            chosen_provider = "anthropic"
        else:
            raise RuntimeError(
                "No LLM API key found. Set OPENAI_API_KEY (or GEMINI_API_KEY / ANTHROPIC_API_KEY), "
                "or use Coding Agent mode (`litagent packet` + `litagent save-note`) without an API key."
            )

    if chosen_provider in ("openai", "openai-compatible", "openrouter", "deepseek", "ollama"):
        resolved_base = (
            base_url
            or os.environ.get("OPENAI_BASE_URL", "").strip()
            or "https://api.openai.com/v1"
        ).rstrip("/")
        api_key = openai_key or ("ollama" if "localhost" in resolved_base or "127.0.0.1" in resolved_base else "")
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is required for OpenAI-compatible provider.")
        return LLMConfig(
            provider="openai",
            model=model or env_model or "gpt-4o-mini",
            api_key=api_key,
            base_url=resolved_base,
        )

    if chosen_provider == "gemini":
        if not gemini_key:
            raise RuntimeError("GEMINI_API_KEY (or GOOGLE_API_KEY) is required for Gemini provider.")
        return LLMConfig(
            provider="gemini",
            model=model or env_model or "gemini-2.5-flash",
            api_key=gemini_key,
            base_url=(base_url or "https://generativelanguage.googleapis.com/v1beta").rstrip("/"),
        )

    if chosen_provider == "anthropic":
        if not anthropic_key:
            raise RuntimeError("ANTHROPIC_API_KEY is required for Anthropic provider.")
        return LLMConfig(
            provider="anthropic",
            model=model or env_model or "claude-3-5-sonnet-latest",
            api_key=anthropic_key,
            base_url=(base_url or "https://api.anthropic.com/v1").rstrip("/"),
        )

    raise ValueError(f"Unsupported provider: {chosen_provider}")


def has_llm_credentials() -> bool:
    return bool(
        os.environ.get("OPENAI_API_KEY", "").strip()
        or os.environ.get("GEMINI_API_KEY", "").strip()
        or os.environ.get("GOOGLE_API_KEY", "").strip()
        or os.environ.get("ANTHROPIC_API_KEY", "").strip()
    )


def extract_json_object(text: str) -> dict[str, Any]:
    """Extract the first JSON object from an LLM response (handles markdown code fences)."""
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if fence:
        cleaned = fence.group(1).strip()
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError("Expected JSON object from LLM response.")
    return parsed


class LLMClient:
    """Zero-dependency REST client for OpenAI-compatible, Gemini, and Anthropic APIs."""

    def __init__(self, config: LLMConfig):
        self.config = config

    def complete(self, system: str, user: str, *, json_mode: bool = False) -> str:
        if self.config.provider == "openai":
            return self._call_openai(system, user, json_mode=json_mode)
        if self.config.provider == "gemini":
            return self._call_gemini(system, user, json_mode=json_mode)
        if self.config.provider == "anthropic":
            return self._call_anthropic(system, user)
        raise ValueError(f"Unknown provider: {self.config.provider}")

    def complete_json(self, system: str, user: str) -> dict[str, Any]:
        raw = self.complete(system, user, json_mode=True)
        return extract_json_object(raw)

    def _call_openai(self, system: str, user: str, *, json_mode: bool) -> str:
        payload: dict[str, Any] = {
            "model": self.config.model,
            "temperature": self.config.temperature,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        body = json.dumps(payload).encode("utf-8")
        raw, _ = request_bytes(
            f"{self.config.base_url}/chat/completions",
            method="POST",
            headers={
                "Authorization": f"Bearer {self.config.api_key}",
                "Content-Type": "application/json",
            },
            data=body,
            timeout=self.config.timeout,
            retries=2,
        )
        data = json.loads(raw.decode("utf-8"))
        return str(data["choices"][0]["message"]["content"])

    def _call_gemini(self, system: str, user: str, *, json_mode: bool) -> str:
        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"temperature": self.config.temperature},
        }
        if json_mode:
            payload["generationConfig"]["responseMimeType"] = "application/json"
        url = f"{self.config.base_url}/models/{self.config.model}:generateContent?key={self.config.api_key}"
        raw, _ = request_bytes(
            url,
            method="POST",
            headers={"Content-Type": "application/json"},
            data=json.dumps(payload).encode("utf-8"),
            timeout=self.config.timeout,
            retries=2,
        )
        data = json.loads(raw.decode("utf-8"))
        parts = data["candidates"][0]["content"]["parts"]
        return "".join(p.get("text", "") for p in parts)

    def _call_anthropic(self, system: str, user: str) -> str:
        payload = {
            "model": self.config.model,
            "max_tokens": 4096,
            "temperature": self.config.temperature,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        raw, _ = request_bytes(
            f"{self.config.base_url}/messages",
            method="POST",
            headers={
                "x-api-key": self.config.api_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            },
            data=json.dumps(payload).encode("utf-8"),
            timeout=self.config.timeout,
            retries=2,
        )
        data = json.loads(raw.decode("utf-8"))
        return "".join(block.get("text", "") for block in data.get("content", []) if block.get("type") == "text")
