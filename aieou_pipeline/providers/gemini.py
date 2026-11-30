"""Google Gemini API (generateContent).

Docs: https://ai.google.dev/api/generate-content

Settings ([providers.<name>] with type = "gemini"):
  api_key_env   default GEMINI_API_KEY
  base_url      default https://generativelanguage.googleapis.com/v1beta

Surface `params` are merged into the request body, e.g.
  params = { generationConfig = { maxOutputTokens = 8192 } }
"""
from __future__ import annotations

import os
import time
import urllib.parse

from .base import FetchResult, Normalized, Provider
from .llm import build_normalized, error_message, post_json, retry_after

DEFAULT_BASE = "https://generativelanguage.googleapis.com/v1beta"


class GeminiProvider(Provider):
    name = "gemini"

    def __init__(self, settings: dict, dry_run: bool = False):
        super().__init__(settings, dry_run)
        self.base_url = settings.get("base_url", DEFAULT_BASE).rstrip("/")
        self.key_env = settings.get("api_key_env", "GEMINI_API_KEY")
        self.api_key = os.environ.get(self.key_env, "")

    def check_ready(self) -> None:
        if not self.dry_run and not self.api_key:
            raise SystemExit(f"Gemini key not found. Set it first, e.g.  export {self.key_env}=your_key")

    def redact(self, text: str) -> str:
        return text.replace(self.api_key, "REDACTED") if self.api_key else text

    def fetch(self, surface: dict, prompt: str, timeout_s: float) -> FetchResult:
        body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}]}
        if surface.get("system"):
            body["systemInstruction"] = {"parts": [{"text": surface["system"]}]}
        body.update(surface.get("params", {}))
        params = {"model": surface["engine"], **body}

        started = time.monotonic()
        if self.dry_run:
            status, payload, headers = 200, _mock_payload(surface["engine"]), {}
        else:
            model = urllib.parse.quote(surface["engine"], safe="")
            status, payload, headers = post_json(
                f"{self.base_url}/models/{model}:generateContent", body,
                {"x-goog-api-key": self.api_key}, timeout_s)
        result = FetchResult(outcome="retry", request_params=params, http_status=status,
                             latency_s=round(time.monotonic() - started, 3))

        if status == 200 and isinstance(payload, dict):
            # A prompt blocked by safety filters comes back as 200 with no
            # candidates and a promptFeedback.blockReason: that is data.
            result.outcome, result.payload = "ok", payload
            result.provider_search_id = payload.get("responseId")
            return result

        message = error_message(payload)
        result.error = f"HTTP {status}: {message}" if status else message
        if status in (401, 403):
            result.outcome = "abort"
        elif status == 429:
            result.retry_after_s = retry_after(headers) or 60
        elif status in (400, 404):
            result.outcome = "fail"
        return result

    def normalize(self, surface: dict, payload: dict) -> Normalized:
        candidates = payload.get("candidates") or []
        first = candidates[0] if candidates else {}
        parts = (first.get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts
                       if isinstance(p, dict) and not p.get("thought"))
        usage = payload.get("usageMetadata") or {}
        flags = {
            "model": payload.get("modelVersion"),
            "finish_reason": first.get("finishReason"),
            "truncated": first.get("finishReason") == "MAX_TOKENS",
            "input_tokens": usage.get("promptTokenCount"),
            "output_tokens": usage.get("candidatesTokenCount"),
            "thinking_tokens": usage.get("thoughtsTokenCount"),
        }
        block = (payload.get("promptFeedback") or {}).get("blockReason")
        if block:
            flags["refusal"] = f"prompt blocked: {block}"
        elif first.get("finishReason") in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII"):
            flags["refusal"] = f"answer blocked: {first['finishReason']}"
        return build_normalized(text, flags)


def _mock_payload(model: str) -> dict:
    """Fake response in Gemini's shape, for --dry-run. Contains no real data."""
    return {"responseId": "mock", "modelVersion": model,
            "candidates": [{"finishReason": "STOP", "content": {"role": "model", "parts": [
                {"text": "MOCK answer. Source: https://example.org/a"}]}}],
            "usageMetadata": {"promptTokenCount": 20, "candidatesTokenCount": 10}}
