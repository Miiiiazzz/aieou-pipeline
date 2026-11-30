"""Registry of data sources. Add new provider classes here."""
from .anthropic_api import AnthropicProvider
from .base import Provider
from .gemini import GeminiProvider
from .openai_compat import OpenAICompatProvider
from .serpapi import SerpApiProvider

REGISTRY: dict[str, type[Provider]] = {
    "serpapi": SerpApiProvider,
    "openai_compat": OpenAICompatProvider,
    "anthropic": AnthropicProvider,
    "gemini": GeminiProvider,
}


def get_provider(name: str, cfg: dict) -> Provider:
    """`name` is a [providers.<name>] section. Its `type` picks the class
    (default: the section name), so one class can back several sections,
    e.g. two local model servers on different ports."""
    settings = cfg["providers"].get(name, {})
    kind = settings.get("type", name)
    if kind not in REGISTRY:
        raise SystemExit(f"Unknown provider type '{kind}' (providers.{name}). Known: {sorted(REGISTRY)}")
    return REGISTRY[kind](settings, dry_run=cfg["dry_run"])
