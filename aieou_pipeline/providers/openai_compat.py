"""Any server that speaks the OpenAI Chat Completions API.

Covers both
  - local open-weight models served by llama.cpp (`llama-server`), vLLM, Ollama
    or LM Studio: Llama-4-Maverick-17B-128E-Instruct (GGUF), MedGemma-27B, ...
  - commercial APIs with this interface: OpenAI, and others via `base_url`.

Settings ([providers.<name>] with type = "openai_compat"):
  base_url      e.g. "http://localhost:8080/v1" or "https://api.openai.com/v1"
  api_key_env   environment variable holding the key; leave out for a local
                server (the server is then pinged before the run starts)
"""
from __future__ import annotations

import os
import time
import urllib.request

from .base import FetchResult, Normalized, Provider
from .llm import build_normalized, error_message, post_json, retry_after


class OpenAICompatProvider(Provider):
    name = "openai_compat"

    def __init__(self, settings: dict, dry_run: bool = False):
        super().__init__(settings, dry_run)
        self.base_url = settings.get("base_url", "https://api.openai.com/v1").rstrip("/")
        self.key_env = settings.get("api_key_env", "")
        self.api_key = os.environ.get(self.key_env, "") if self.key_env else ""

    def check_ready(self) -> None:
        if self.dry_run:
            return
        if self.key_env:
            if not self.api_key:
                raise SystemExit(f"API key for {self.base_url} not found. "
                                 f"Set it first, e.g.  export {self.key_env}=your_key")
            return
        try:  # local server: make sure it is up before queuing work on it
            with urllib.request.urlopen(self.base_url + "/models", timeout=10):
                pass
        except Exception as exc:
            raise SystemExit(f"Model server at {self.base_url} is not reachable ({exc}). "
                             "Start it first (see README).")

    def redact(self, text: str) -> str:
        return text.replace(self.api_key, "REDACTED") if self.api_key else text

    def fetch(self, surface: dict, prompt: str, timeout_s: float) -> FetchResult:
        messages = []
        if surface.get("system"):
            messages.append({"role": "system", "content": surface["system"]})
        messages.append({"role": "user", "content": prompt})
        body = {"model": surface["engine"], "messages": messages, **surface.get("params", {})}
        params = {"base_url": self.base_url, **body}

        started = time.monotonic()
        if self.dry_run:
            status, payload, headers = 200, _mock_payload(surface["engine"]), {}
        else:
            auth = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
            status, payload, headers = post_json(self.base_url + "/chat/completions", body, auth, timeout_s)
        result = FetchResult(outcome="retry", request_params=params, http_status=status,
                             latency_s=round(time.monotonic() - started, 3))

        if status == 200 and isinstance(payload, dict) and payload.get("choices") is not None:
            result.outcome, result.payload = "ok", payload
            result.provider_search_id = payload.get("id")
            return result

        message = error_message(payload)
        result.error = f"HTTP {status}: {message}" if status else message
        if status in (401, 403):
            result.outcome = "abort"
        elif status == 429:
            if "insufficient_quota" in str(payload) or "quota" in message.lower():
                result.outcome = "abort"       # out of credit: retrying will not help
            else:
                result.retry_after_s = retry_after(headers) or 30
        elif status in (400, 404, 422):
            result.outcome = "fail"            # bad parameters or unknown model
        return result

    def normalize(self, surface: dict, payload: dict) -> Normalized:
        choice = (payload.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        content = message.get("content") or ""
        if isinstance(content, list):          # some servers return content parts
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        usage = payload.get("usage") or {}
        flags = {
            "model": payload.get("model"),
            "finish_reason": choice.get("finish_reason"),
            "truncated": choice.get("finish_reason") == "length",
            "input_tokens": usage.get("prompt_tokens"),
            "output_tokens": usage.get("completion_tokens"),
        }
        if message.get("refusal"):
            flags["refusal"] = message["refusal"]
        if message.get("reasoning_content"):
            flags["reasoning_present"] = True
        if payload.get("system_fingerprint"):
            flags["system_fingerprint"] = payload["system_fingerprint"]
        return build_normalized(content, flags)


def _mock_payload(model: str) -> dict:
    """Fake response in Chat Completions shape, for --dry-run. Contains no real data."""
    return {"id": "mock", "object": "chat.completion", "model": model,
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant",
                                     "content": "MOCK answer. See [MOCK source](https://example.org/a) "
                                                "and https://example.com/b."}}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 12, "total_tokens": 32}}
