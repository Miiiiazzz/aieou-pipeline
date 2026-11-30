"""Helpers shared by the LLM providers (OpenAI-compatible, Anthropic, Gemini).

An LLM surface sends the prompt as a single user message and stores the full
JSON response. Its normalized form is the answer text plus any URLs the model
wrote into that text (kind `answer_link`).
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

from .base import Normalized, item

_MD_LINK = re.compile(r"\[([^\]]{1,300})\]\((https?://[^\s)]+)\)")
_BARE_URL = re.compile(r"https?://[^\s<>\"'()\[\]]+")
_TRAILING = ".,;:!?*_`'\""


def post_json(url: str, body: dict, headers: dict, timeout_s: float):
    """POST a JSON body. Returns (status, parsed JSON or text, response headers).

    status is None when no HTTP response arrived (timeout, refused connection).
    """
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            status, text, resp_headers = resp.status, resp.read().decode("utf-8", "replace"), resp.headers
    except urllib.error.HTTPError as exc:
        status, text, resp_headers = exc.code, exc.read().decode("utf-8", "replace"), exc.headers
    except Exception as exc:  # timeouts, DNS, connection refused/reset
        return None, f"{type(exc).__name__}: {exc}", {}
    try:
        return status, json.loads(text), resp_headers
    except json.JSONDecodeError:
        return status, text, resp_headers


def retry_after(headers) -> float | None:
    try:
        value = headers.get("retry-after") if headers else None
        return float(value) if value else None
    except (TypeError, ValueError):
        return None


def build_normalized(answer_text: str, flags: dict) -> Normalized:
    out = Normalized(answer_text=answer_text or "", flags=dict(flags))
    seen = set()
    titled = {url: title for title, url in _MD_LINK.findall(out.answer_text)}
    for match in _BARE_URL.finditer(out.answer_text):
        url = match.group(0).rstrip(_TRAILING)
        if url in seen:
            continue
        seen.add(url)
        out.items.append(item("answer_link", len(seen), titled.get(url), url))
    out.flags["answer_present"] = bool(out.answer_text.strip())
    return out


def error_message(body) -> str:
    """Pull a readable message out of an error response from any provider."""
    if isinstance(body, dict):
        err = body.get("error", body)
        if isinstance(err, dict):
            return str(err.get("message") or err.get("status") or err)[:300]
        return str(err)[:300]
    return str(body)[:300]
