"""
clasp/cache/semantic_cache.py
=============================
Context-scoped Semantic Cache using sentence-transformers and FAISS.
Requires `pip install clasp[semantic]`.

Safety invariant
----------------
Semantic similarity is ONLY evaluated within an identical request context.
Every cache bucket is partitioned by a SHA-256 context key covering:

  * ``model``
  * ``system``
  * ``tools`` (name-sorted) and ``tool_choice``
  * ``temperature``, ``top_p``, ``top_k``, ``max_tokens``
  * full prior conversation history (``messages[:-1]``)

As a result, identical follow-up phrasing such as ``"fix it"`` across two
different sessions, models, system prompts, or tool sets NEVER collides.

Additional guards:
  * Only caches turns where the final message has ``role == "user"``.
  * Skips messages containing non-text content blocks (images, tool results, etc.).
  * Skips messages exceeding ``max_query_chars`` rather than truncating.
  * Bounds memory with LRU context eviction (``max_contexts``) and per-context
    entry caps (``max_entries_per_context``).
"""

from __future__ import annotations

import asyncio
import math
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from loguru import logger

from clasp.utils.hash import hash_request

try:
    from sentence_transformers import SentenceTransformer

    _HAS_SENTENCE_TRANSFORMERS = True
except ImportError:
    SentenceTransformer = None  # type: ignore[assignment]
    _HAS_SENTENCE_TRANSFORMERS = False

try:
    import faiss

    _HAS_FAISS = True
except ImportError:
    faiss = None  # type: ignore[assignment]
    _HAS_FAISS = False

_HAS_SEMANTIC_DEPS = _HAS_SENTENCE_TRANSFORMERS and _HAS_FAISS

DEFAULT_EMBEDDING_DIM = 384
DEFAULT_MAX_CONTEXTS = 200
DEFAULT_MAX_ENTRIES_PER_CONTEXT = 50
DEFAULT_MAX_QUERY_CHARS = 2000


class _ExactCosineIndex:
    """Minimal exact inner-product index used when FAISS is absent (e.g. unit tests)."""

    def __init__(self) -> None:
        self._vectors: list[list[float]] = []

    @property
    def ntotal(self) -> int:
        return len(self._vectors)

    def add(self, vec: Any) -> None:
        row = _to_float_list(vec[0] if len(vec) and hasattr(vec[0], "__len__") else vec)
        self._vectors.append(_normalize(row))

    def search(self, vec: Any, k: int = 1) -> tuple[list[list[float]], list[list[int]]]:
        if not self._vectors or k <= 0:
            return [[0.0]], [[-1]]
        query = _normalize(_to_float_list(vec[0] if len(vec) and hasattr(vec[0], "__len__") else vec))
        best_score = -1.0
        best_idx = -1
        for idx, stored in enumerate(self._vectors):
            if len(stored) != len(query):
                continue
            score = sum(a * b for a, b in zip(query, stored))
            if score > best_score:
                best_score = score
                best_idx = idx
        return [[best_score]], [[best_idx]]


def _to_float_list(vec: Any) -> list[float]:
    return [float(x) for x in vec]


def _normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vec))
    if norm == 0.0:
        return vec
    return [x / norm for x in vec]


@dataclass
class _ContextBucket:
    index: Any
    responses: list[list[bytes]] = field(default_factory=list)


class SemanticCache:
    def __init__(
        self,
        threshold: float = 0.95,
        *,
        max_contexts: int = DEFAULT_MAX_CONTEXTS,
        max_entries_per_context: int = DEFAULT_MAX_ENTRIES_PER_CONTEXT,
        max_query_chars: int = DEFAULT_MAX_QUERY_CHARS,
        encoder: Any | None = None,
        index_factory: Callable[[], Any] | None = None,
        embedding_dim: int = DEFAULT_EMBEDDING_DIM,
    ) -> None:
        self.threshold = threshold
        self.max_contexts = max_contexts
        self.max_entries_per_context = max_entries_per_context
        self.max_query_chars = max_query_chars
        self._embedding_dim = embedding_dim
        self._lock = asyncio.Lock()
        self._buckets: OrderedDict[str, _ContextBucket] = OrderedDict()

        # Observability counters
        self._hits = 0
        self._misses = 0
        self._writes = 0
        self._skipped = 0

        if index_factory is not None:
            self._index_factory = index_factory
        elif _HAS_FAISS:
            self._index_factory = lambda: faiss.IndexFlatIP(self._embedding_dim)
        else:
            self._index_factory = _ExactCosineIndex

        if encoder is not None:
            self.model = encoder
            self._enabled = True
            return

        if not _HAS_SEMANTIC_DEPS:
            logger.warning(
                "Semantic Cache requested but dependencies are missing. "
                "Install with: pip install .[semantic]"
            )
            self.model = None
            self._enabled = False
            return

        logger.info("Semantic Cache: Loading all-MiniLM-L6-v2 embedding model...")
        self.model = SentenceTransformer("all-MiniLM-L6-v2")
        self._enabled = True
        logger.info("Semantic Cache: Ready.")

    @property
    def enabled(self) -> bool:
        return self._enabled and self.model is not None

    def _compute_context_key(self, request_body: dict[str, Any]) -> str | None:
        """
        Hash everything that defines the request context EXCEPT the final user message text.
        Returns ``None`` if the request is not eligible for semantic caching.
        """
        messages = request_body.get("messages")
        if not isinstance(messages, list) or not messages:
            return None

        last_msg = messages[-1]
        if not isinstance(last_msg, dict) or last_msg.get("role") != "user":
            return None

        context_payload = {**request_body, "messages": messages[:-1]}
        return hash_request(context_payload)

    def _extract_query(self, request_body: dict[str, Any]) -> str | None:
        """
        Extract the text of the final user message if and only if it is pure text
        and fits within ``max_query_chars`` (never silently truncates).
        """
        messages = request_body.get("messages")
        if not isinstance(messages, list) or not messages:
            return None

        last_msg = messages[-1]
        if not isinstance(last_msg, dict) or last_msg.get("role") != "user":
            return None

        content = last_msg.get("content", "")
        if isinstance(content, str):
            text = content.strip()
        elif isinstance(content, list):
            parts: list[str] = []
            for block in content:
                if not isinstance(block, dict) or block.get("type") != "text":
                    # Non-text blocks (images, tool_result, documents, etc.) bypass semantic cache.
                    return None
                block_text = block.get("text", "")
                if not isinstance(block_text, str):
                    return None
                parts.append(block_text)
            text = " ".join(parts).strip()
        else:
            return None

        if not text or len(text) > self.max_query_chars:
            return None

        return text

    def _encode_query(self, query: str) -> Any:
        return self.model.encode([query], normalize_embeddings=True)

    def _sync_lookup(self, context_key: str, query: str) -> list[bytes] | None:
        bucket = self._buckets.get(context_key)
        if bucket is None or bucket.index.ntotal == 0:
            return None

        vec = self._encode_query(query)
        distances, indices = bucket.index.search(vec, k=1)
        idx = int(indices[0][0])
        score = float(distances[0][0])
        if idx >= 0 and idx < len(bucket.responses) and score >= self.threshold:
            self._buckets.move_to_end(context_key)
            return bucket.responses[idx]
        return None

    def _sync_store(self, context_key: str, query: str, response_chunks: list[bytes]) -> bool:
        bucket = self._buckets.get(context_key)
        if bucket is None:
            bucket = _ContextBucket(index=self._index_factory())
            self._buckets[context_key] = bucket
            while len(self._buckets) > self.max_contexts:
                self._buckets.popitem(last=False)
        else:
            self._buckets.move_to_end(context_key)

        if len(bucket.responses) >= self.max_entries_per_context:
            return False

        vec = self._encode_query(query)
        bucket.index.add(vec)
        bucket.responses.append(list(response_chunks))
        return True

    async def lookup(self, request_body: dict[str, Any]) -> list[bytes] | None:
        """Asynchronous context-scoped lookup of a semantic match."""
        if not self.enabled:
            return None

        context_key = self._compute_context_key(request_body)
        query = self._extract_query(request_body)
        if context_key is None or query is None:
            self._skipped += 1
            return None

        async with self._lock:
            result = await asyncio.to_thread(self._sync_lookup, context_key, query)

        if result is not None:
            self._hits += 1
            logger.info("semantic cache hit!", context=context_key[:12])
        else:
            self._misses += 1
        return result

    async def store(self, request_body: dict[str, Any], response_chunks: list[bytes]) -> None:
        """Asynchronously store a query-response pair inside its context bucket."""
        if not self.enabled or not response_chunks:
            return

        context_key = self._compute_context_key(request_body)
        query = self._extract_query(request_body)
        if context_key is None or query is None:
            self._skipped += 1
            return

        async with self._lock:
            stored = await asyncio.to_thread(
                self._sync_store, context_key, query, response_chunks
            )
            if stored:
                self._writes += 1
                logger.debug(
                    "semantic cache: stored entry",
                    context=context_key[:12],
                    contexts=len(self._buckets),
                    bucket_entries=len(self._buckets[context_key].responses),
                )

    async def clear(self) -> int:
        """Remove all cached contexts and entries. Returns total entries removed."""
        async with self._lock:
            removed = sum(len(b.responses) for b in self._buckets.values())
            self._buckets.clear()
        logger.info("semantic cache: cleared", entries=removed)
        return removed

    def stats(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "contexts": len(self._buckets),
            "entries": sum(len(b.responses) for b in self._buckets.values()),
            "hits": self._hits,
            "misses": self._misses,
            "writes": self._writes,
            "skipped": self._skipped,
            "threshold": self.threshold,
            "max_contexts": self.max_contexts,
            "max_entries_per_context": self.max_entries_per_context,
        }


# Singleton Pattern
_semantic_cache: SemanticCache | None = None


def get_semantic_cache(threshold: float = 0.95) -> SemanticCache:
    """Return the global SemanticCache instance, instantiating it if necessary."""
    global _semantic_cache
    if _semantic_cache is None:
        _semantic_cache = SemanticCache(threshold)
    else:
        _semantic_cache.threshold = threshold
    return _semantic_cache


def peek_semantic_cache() -> SemanticCache | None:
    """Return the existing SemanticCache instance without initializing it."""
    return _semantic_cache


def reset_semantic_cache() -> None:
    """Drop the global SemanticCache singleton (primarily for tests)."""
    global _semantic_cache
    _semantic_cache = None
