"""Anthropic Claude API (Messages), through the official `anthropic` SDK.

Needs `pip install anthropic` (only when an Anthropic surface is configured).

Settings ([providers.<name>] with type = "anthropic"):
  api_key_env   default ANTHROPIC_API_KEY

Surface `params` are passed to messages.create, e.g.
  params = { max_tokens = 16000, output_config = { effort = "medium" } }

Refusal fallbacks to another model are deliberately NOT enabled: a fallback
answer would come from a different model than the one named in `engine`. A
refusal is stored as data (flags.refusal, finish_reason "refusal").
"""
from __future__ import annotations

import os
import time

from .base import FetchResult, Normalized, Provider
from .llm import build_normalized

DEFAULT_MAX_TOKENS = 16000


class AnthropicProvider(Provider):
    name = "anthropic"

    def __init__(self, settings: dict, dry_run: bool = False):
        super().__init__(settings, dry_run)
        self.key_env = settings.get("api_key_env", "ANTHROPIC_API_KEY")
        self.api_key = os.environ.get(self.key_env, "")
        self._client = None

    def check_ready(self) -> None:
        if self.dry_run:
            return
        try:
            import anthropic  # noqa: F401
        except ImportError:
            raise SystemExit("The Anthropic surfaces need the SDK:  pip install anthropic")
        if not self.api_key:
            raise SystemExit(f"Anthropic key not found. Set it first, e.g.  export {self.key_env}=your_key")

    def redact(self, text: str) -> str:
        return text.replace(self.api_key, "REDACTED") if self.api_key else text

    def _get_client(self):
        if self._client is None:
            import anthropic
            # The pipeline does its own retries and pacing, so the SDK's are off.
            self._client = anthropic.Anthropic(api_key=self.api_key, max_retries=0)
        return self._client

    def fetch(self, surface: dict, prompt: str, timeout_s: float) -> FetchResult:
        body = {"model": surface["engine"], "max_tokens": DEFAULT_MAX_TOKENS,
                "messages": [{"role": "user", "content": prompt}]}
        if surface.get("system"):
            body["system"] = surface["system"]
        body.update(surface.get("params", {}))
        result = FetchResult(outcome="retry", request_params=dict(body))

        started = time.monotonic()
        if self.dry_run:
            result.outcome, result.http_status = "ok", 200
            result.payload = _mock_payload(surface["engine"])
            result.provider_search_id = "mock"
            return result

        import anthropic
        try:
            message = self._get_client().with_options(timeout=timeout_s).messages.create(**body)
        except anthropic.AuthenticationError as exc:
            result.outcome, result.http_status, result.error = "abort", exc.status_code, str(exc)[:300]
        except anthropic.PermissionDeniedError as exc:
            result.outcome, result.http_status, result.error = "abort", exc.status_code, str(exc)[:300]
        except anthropic.RateLimitError as exc:
            result.http_status, result.error = exc.status_code, str(exc)[:300]
            try:
                result.retry_after_s = float(exc.response.headers.get("retry-after") or 30)
            except (TypeError, ValueError):
                result.retry_after_s = 30
        except anthropic.BadRequestError as exc:
            result.http_status, result.error = exc.status_code, str(exc)[:300]
            # Out of credit arrives as a 400; it is an account problem, not a job problem.
            result.outcome = "abort" if "credit balance" in str(exc).lower() else "fail"
        except anthropic.NotFoundError as exc:
            result.outcome, result.http_status, result.error = "fail", exc.status_code, str(exc)[:300]
        except anthropic.APIStatusError as exc:   # 5xx, 529 overloaded: retry
            result.http_status, result.error = exc.status_code, str(exc)[:300]
        except anthropic.APIConnectionError as exc:  # includes timeouts: retry
            result.error = f"{type(exc).__name__}: {exc}"[:300]
        else:
            result.outcome, result.http_status = "ok", 200
            result.payload = message.model_dump(mode="json")
            result.provider_search_id = message.id
        result.latency_s = round(time.monotonic() - started, 3)
        return result

    def normalize(self, surface: dict, payload: dict) -> Normalized:
        blocks = payload.get("content") or []
        text = "".join(b.get("text", "") for b in blocks
                       if isinstance(b, dict) and b.get("type") == "text")
        usage = payload.get("usage") or {}
        stop = payload.get("stop_reason")
        flags = {
            "model": payload.get("model"),
            "finish_reason": stop,
            "truncated": stop == "max_tokens",
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
        }
        if stop == "refusal":
            details = payload.get("stop_details") or {}
            flags["refusal"] = details.get("category") or "refusal"
        return build_normalized(text, flags)


def _mock_payload(model: str) -> dict:
    """Fake response in Messages API shape, for --dry-run. Contains no real data."""
    return {"id": "mock", "type": "message", "role": "assistant", "model": model,
            "content": [{"type": "text", "text": "MOCK answer. Source: https://example.org/a"}],
            "stop_reason": "end_turn", "stop_details": None,
            "usage": {"input_tokens": 20, "output_tokens": 10}}
