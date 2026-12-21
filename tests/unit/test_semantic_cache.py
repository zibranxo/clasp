"""
tests/unit/test_semantic_cache.py
=================================
Offline unit tests for context-scoped SemanticCache.
Uses a deterministic fake encoder so tests require no ML downloads or FAISS.
"""

from __future__ import annotations

import pytest

from clasp.cache.semantic_cache import SemanticCache


class _DeterministicEncoder:
    """Maps known phrases to fixed unit vectors; falls back to hash-based orthogonal vectors."""

    def __init__(self, vectors: dict[str, list[float]] | None = None) -> None:
        self._vectors = vectors or {}

    def encode(self, texts: list[str], normalize_embeddings: bool = True) -> list[list[float]]:
        out: list[list[float]] = []
        for text in texts:
            if text in self._vectors:
                out.append(list(self._vectors[text]))
            else:
                # Orthogonal-ish simple bag of character buckets for deterministic testing.
                vec = [0.0, 0.0, 0.0, 0.0]
                for i, ch in enumerate(text):
                    vec[i % 4] += float(ord(ch) % 17 + 1)
                out.append(vec)
        return out


def _req(
    user_content,
    *,
    model: str = "claude-sonnet-4-5",
    system: str = "You are a helpful coding assistant.",
    history: list[dict] | None = None,
    tools: list[dict] | None = None,
    tool_choice: dict | None = None,
    temperature: float | None = None,
) -> dict:
    messages = list(history or []) + [{"role": "user", "content": user_content}]
    payload: dict = {"model": model, "messages": messages, "system": system}
    if tools is not None:
        payload["tools"] = tools
    if tool_choice is not None:
        payload["tool_choice"] = tool_choice
    if temperature is not None:
        payload["temperature"] = temperature
    return payload


@pytest.mark.asyncio
async def test_identical_last_message_different_history_does_not_collide():
    encoder = _DeterministicEncoder({"fix it": [1.0, 0.0, 0.0, 0.0]})
    cache = SemanticCache(threshold=0.95, encoder=encoder)

    session_a = _req(
        "fix it",
        history=[{"role": "user", "content": "Bug in auth.py line 10"}],
    )
    session_b = _req(
        "fix it",
        history=[{"role": "user", "content": "Bug in billing.py line 42"}],
    )

    await cache.store(session_a, [b"data: auth-fix\n\n"])

    assert await cache.lookup(session_a) == [b"data: auth-fix\n\n"]
    assert await cache.lookup(session_b) is None


@pytest.mark.asyncio
async def test_different_system_prompt_does_not_collide():
    encoder = _DeterministicEncoder({"summarize this": [1.0, 0.0, 0.0, 0.0]})
    cache = SemanticCache(threshold=0.95, encoder=encoder)

    req_a = _req("summarize this", system="Respond in JSON only.")
    req_b = _req("summarize this", system="Respond in bullet points.")

    await cache.store(req_a, [b"data: json\n\n"])
    assert await cache.lookup(req_b) is None


@pytest.mark.asyncio
async def test_different_model_does_not_collide():
    encoder = _DeterministicEncoder({"hello": [1.0, 0.0, 0.0, 0.0]})
    cache = SemanticCache(threshold=0.95, encoder=encoder)

    req_a = _req("hello", model="model-a")
    req_b = _req("hello", model="model-b")

    await cache.store(req_a, [b"data: a\n\n"])
    assert await cache.lookup(req_b) is None


@pytest.mark.asyncio
async def test_different_tools_do_not_collide_but_reordered_tools_match():
    encoder = _DeterministicEncoder({"check status": [1.0, 0.0, 0.0, 0.0]})
    cache = SemanticCache(threshold=0.95, encoder=encoder)

    tool_a = {"name": "alpha", "description": "a"}
    tool_b = {"name": "beta", "description": "b"}

    req_ab = _req("check status", tools=[tool_a, tool_b])
    req_ba = _req("check status", tools=[tool_b, tool_a])
    req_only_a = _req("check status", tools=[tool_a])

    await cache.store(req_ab, [b"data: both-tools\n\n"])

    assert await cache.lookup(req_ba) == [b"data: both-tools\n\n"]
    assert await cache.lookup(req_only_a) is None


@pytest.mark.asyncio
async def test_different_temperature_does_not_collide():
    encoder = _DeterministicEncoder({"write a test": [1.0, 0.0, 0.0, 0.0]})
    cache = SemanticCache(threshold=0.95, encoder=encoder)

    await cache.store(_req("write a test", temperature=0.0), [b"data: det\n\n"])
    assert await cache.lookup(_req("write a test", temperature=0.8)) is None


@pytest.mark.asyncio
async def test_paraphrase_hits_within_same_context_and_misses_below_threshold():
    encoder = _DeterministicEncoder(
        {
            "write a python script": [1.0, 0.0, 0.0, 0.0],
            "give me python code": [0.98, 0.198, 0.0, 0.0],  # cosine ~ 0.98
            "cook pasta": [0.0, 1.0, 0.0, 0.0],               # cosine = 0.0
        }
    )
    cache = SemanticCache(threshold=0.95, encoder=encoder)

    await cache.store(_req("write a python script"), [b"data: py\n\n"])

    assert await cache.lookup(_req("give me python code")) == [b"data: py\n\n"]
    assert await cache.lookup(_req("cook pasta")) is None


@pytest.mark.asyncio
async def test_non_text_blocks_and_assistant_final_message_bypass_cache():
    encoder = _DeterministicEncoder({"describe": [1.0, 0.0, 0.0, 0.0]})
    cache = SemanticCache(threshold=0.95, encoder=encoder)

    img_req = _req(
        [
            {"type": "text", "text": "describe"},
            {"type": "image", "source": {"type": "base64", "data": "abc"}},
        ]
    )
    tool_result_req = _req([{"type": "tool_result", "tool_use_id": "1", "content": "ok"}])
    assistant_last_req = {
        "model": "claude-sonnet-4-5",
        "system": "You are a helpful coding assistant.",
        "messages": [
            {"role": "user", "content": "describe"},
            {"role": "assistant", "content": "Sure,"},
        ],
    }

    await cache.store(img_req, [b"data: img\n\n"])
    await cache.store(tool_result_req, [b"data: tool\n\n"])
    await cache.store(assistant_last_req, [b"data: asst\n\n"])

    assert cache.stats()["entries"] == 0
    assert await cache.lookup(img_req) is None
    assert await cache.lookup(tool_result_req) is None
    assert await cache.lookup(assistant_last_req) is None


@pytest.mark.asyncio
async def test_oversized_query_is_skipped_rather_than_truncated():
    encoder = _DeterministicEncoder()
    cache = SemanticCache(threshold=0.95, max_query_chars=50, encoder=encoder)

    prefix = "a" * 50
    await cache.store(_req(prefix + " suffix-one"), [b"data: one\n\n"])

    assert cache.stats()["entries"] == 0
    assert await cache.lookup(_req(prefix + " suffix-two")) is None


@pytest.mark.asyncio
async def test_clear_and_context_eviction():
    encoder = _DeterministicEncoder({"ping": [1.0, 0.0, 0.0, 0.0]})
    cache = SemanticCache(threshold=0.95, max_contexts=2, encoder=encoder)

    r1 = _req("ping", system="s1")
    r2 = _req("ping", system="s2")
    r3 = _req("ping", system="s3")

    await cache.store(r1, [b"data: 1\n\n"])
    await cache.store(r2, [b"data: 2\n\n"])
    await cache.store(r3, [b"data: 3\n\n"])

    assert cache.stats()["contexts"] == 2
    assert await cache.lookup(r1) is None  # evicted LRU context
    assert await cache.lookup(r2) == [b"data: 2\n\n"]
    assert await cache.lookup(r3) == [b"data: 3\n\n"]

    removed = await cache.clear()
    assert removed == 2
    assert cache.stats()["entries"] == 0
    assert await cache.lookup(r2) is None
