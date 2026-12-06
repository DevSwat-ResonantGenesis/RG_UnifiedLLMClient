"""Per-request usage meter.

While a meter is active (see `start_meter`), every successful LLM call made through
UnifiedLLMClient in the same async context records its provider, model, measured tokens and
key source. Services charge the collected usage to the user when the request finishes.
Tasks spawned with asyncio inherit the active meter, so background calls are captured too.
"""
from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

CHARS_PER_TOKEN = 4  # only used when a provider streams without reporting usage


@dataclass
class UsageMeter:
    usages: List[Dict[str, Any]] = field(default_factory=list)
    closed: bool = False  # set once the request has been charged; later calls are not added

    def add(self, provider: str, model: str, prompt_tokens: int, completion_tokens: int, key_source: str,
            estimated: bool = False, cached_tokens: int = 0) -> None:
        if self.closed:
            return
        self.usages.append({
            "kind": "llm",
            "provider": provider,
            "model": model,
            "prompt_tokens": int(prompt_tokens or 0),
            "completion_tokens": int(completion_tokens or 0),
            # Prompt-cache hits are billed at the provider's cached-input rate (e.g. 10% for OpenAI).
            **({"cached_tokens": int(cached_tokens)} if cached_tokens else {}),
            "key_source": key_source or "platform",
            **({"estimated": True} if estimated else {}),
        })


_current: ContextVar[Optional[UsageMeter]] = ContextVar("rg_llm_usage_meter", default=None)


def start_meter() -> Tuple[UsageMeter, Token]:
    meter = UsageMeter()
    return meter, _current.set(meter)


def activate(meter: UsageMeter) -> Token:
    """Make an existing meter current (e.g. in a middleware before calling the endpoint)."""
    return _current.set(meter)


def stop_meter(token: Token) -> None:
    _current.reset(token)


def current_meter() -> Optional[UsageMeter]:
    return _current.get()


def cached_tokens(usage: Optional[Dict[str, Any]]) -> int:
    """Cached prompt tokens from an OpenAI-style usage block (prompt_tokens_details.cached_tokens), a normalized
    'cached_tokens' key, or Anthropic's cache_read_input_tokens."""
    if not usage:
        return 0
    details = usage.get("prompt_tokens_details") or {}
    return int(usage.get("cached_tokens") or details.get("cached_tokens") or usage.get("cache_read_input_tokens") or 0)


def record(provider: str, model: str, usage: Optional[Dict[str, Any]], key_source: str) -> None:
    meter = _current.get()
    if meter is not None and usage:
        meter.add(provider, model, usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0), key_source,
                  cached_tokens=cached_tokens(usage))


def record_estimate(provider: str, model: str, messages: List[Dict[str, Any]], output_chars: int, key_source: str) -> None:
    meter = _current.get()
    if meter is None:
        return
    prompt_chars = sum(len(str(m.get("content") or "")) for m in messages or [])
    meter.add(provider, model, prompt_chars // CHARS_PER_TOKEN + 1, output_chars // CHARS_PER_TOKEN + 1,
              key_source, estimated=True)


def record_usage(usage: Dict[str, Any]) -> None:
    """Record a non-text usage entry (e.g. {"kind": "image", "model": ..., "usage": {...}, "key_source": ...})."""
    meter = _current.get()
    if meter is not None and not meter.closed and usage:
        meter.usages.append(dict(usage))
