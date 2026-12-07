"""嵌入客户端：批量、维度校验、失败冷却、查询缓存。"""

from __future__ import annotations

import json

import httpx
import pytest

from devprompt_ai.config import AppConfig
from devprompt_ai.harness.embeddings import EmbeddingClient


def _cfg(**overrides: object) -> AppConfig:
    values: dict[str, object] = {
        "rag_enabled": True,
        "embedding_base_url": "https://example.test/v1",
        "embedding_api_key": "test-key",
        "embedding_model": "test-model",
        "embedding_dim": 3,
        "embedding_batch_size": 2,
        "embedding_timeout": 5.0,
    }
    values.update(overrides)
    return AppConfig(**values)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_embed_texts_batches_and_normalizes() -> None:
    calls: list[list[str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        batch = list(payload["input"])
        calls.append(batch)
        data = [{"index": i, "embedding": [3.0, 4.0, 0.0]} for i in range(len(batch))]
        return httpx.Response(200, json={"data": data})

    client = EmbeddingClient(_cfg(), transport=httpx.MockTransport(handler))
    vectors = await client.embed_texts(["a", "b", "c"])
    assert vectors is not None
    assert len(vectors) == 3
    assert [len(batch) for batch in calls] == [2, 1]
    assert abs(sum(value * value for value in vectors[0]) - 1.0) < 1e-9
    await client.aclose()


@pytest.mark.asyncio
async def test_dimension_mismatch_disables_client() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0, 0.0]}]})

    client = EmbeddingClient(_cfg(), transport=httpx.MockTransport(handler))
    assert await client.embed_texts(["a"]) is None
    assert client.available is False
    await client.aclose()


@pytest.mark.asyncio
async def test_auth_failure_short_circuits_without_retry() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(401, json={"error": "bad key"})

    client = EmbeddingClient(_cfg(), transport=httpx.MockTransport(handler))
    assert await client.embed_texts(["a"]) is None
    assert await client.embed_texts(["b"]) is None
    assert calls == 1
    await client.aclose()


@pytest.mark.asyncio
async def test_embed_one_uses_cache() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        batch = list(json.loads(request.content)["input"])
        return httpx.Response(
            200,
            json={"data": [{"index": i, "embedding": [0.0, 1.0, 0.0]} for i in range(len(batch))]},
        )

    client = EmbeddingClient(_cfg(), transport=httpx.MockTransport(handler))
    first = await client.embed_one("same query")
    second = await client.embed_one("same query")
    assert first == second
    assert calls == 1
    await client.aclose()
