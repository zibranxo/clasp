"""Usage helpers for OpenAI Responses payloads."""

from __future__ import annotations

from typing import Protocol

_DISALLOWED_SPECIAL: tuple[str, ...] = ()


class _TokenEncoder(Protocol):
    def encode(
        self, text: str, *, disallowed_special: tuple[str, ...]
    ) -> list[int]: ...


def _load_encoder() -> _TokenEncoder | None:
    try:
        import tiktoken
    except ImportError:
        return None

    try:
        return tiktoken.get_encoding("cl100k_base")
    except Exception:
        return None


_ENCODER_LOADED = False
_ENCODER: _TokenEncoder | None = None


def _get_encoder() -> _TokenEncoder | None:
    """Lazy-load tiktoken encoding on first use to keep module imports offline-safe."""
    global _ENCODER_LOADED, _ENCODER
    if _ENCODER is not None:
        return _ENCODER
    if _ENCODER_LOADED:
        return None
    _ENCODER_LOADED = True
    _ENCODER = _load_encoder()
    return _ENCODER


def estimate_text_tokens(text: str) -> int:
    """Return a best-effort token estimate for Responses usage details."""
    if not text:
        return 0
    encoder = _get_encoder()
    if encoder is not None:
        return len(encoder.encode(text, disallowed_special=_DISALLOWED_SPECIAL))
    return max(1, len(text) // 4)
