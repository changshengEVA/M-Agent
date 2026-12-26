"""Unit tests for adapters (config, SSE parser, embedding validation) using fakes only."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from m_agent.adapters import (
    EmbeddingClient,
    Endpoint,
    LabConfig,
    ModelAPIError,
    parse_sse_lines,
    read_env,
)


def test_read_env_and_lab_config_optional(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "M_AGENT_LLM_BASE_URL",
        "M_AGENT_LLM_MODEL",
        "M_AGENT_LLM_API_KEY",
        "M_AGENT_LLM_TIMEOUT",
        "M_AGENT_EMBED_BASE_URL",
        "M_AGENT_EMBED_MODEL",
        "M_AGENT_EMBED_API_KEY",
        "M_AGENT_EMBED_DIMENSIONS",
        "M_AGENT_EMBED_TIMEOUT",
    ):
        monkeypatch.delenv(key, raising=False)

    env_file = tmp_path / ".env"
    env_file.write_text(
        "# comment\n"
        "M_AGENT_LLM_BASE_URL='https://api.example.com/v1'\n"
        "M_AGENT_LLM_MODEL=demo-model\n"
        "M_AGENT_LLM_API_KEY=sk-test-123\n"
        "export M_AGENT_EMBED_DIMENSIONS=256\n",
        encoding="utf-8",
    )
    vals = read_env(env_file)
    assert vals["M_AGENT_LLM_BASE_URL"] == "https://api.example.com/v1"
    assert vals["M_AGENT_EMBED_DIMENSIONS"] == "256"

    cfg = LabConfig.load(env_file)
    assert cfg.llm is not None
    assert cfg.embedding is None  # incomplete → None, never raises
    assert cfg.embedding_dimensions == 256
    pub = str(cfg.public())
    assert "sk-test-123" not in pub


def test_endpoint_validation() -> None:
    # HTTPS allowed
    e1 = Endpoint("https://api.example.com/v1", "m", "key", 30)
    assert e1.model == "m"
    # HTTP localhost allowed
    e2 = Endpoint("http://127.0.0.1:8080/v1", "m", "key", 30)
    assert e2.base_url.startswith("http://127.0.0.1")
    e3 = Endpoint("http://localhost:11434/v1", "m", "key", 30)
    assert e3.base_url.startswith("http://localhost")
    # HTTP remote rejected
    with pytest.raises(ValueError):
        Endpoint("http://api.example.com/v1", "m", "key", 30)
    # Query / creds rejected
    with pytest.raises(ValueError):
        Endpoint("https://user:pass@api.example.com/v1", "m", "key", 30)
    with pytest.raises(ValueError):
        Endpoint("https://api.example.com/v1?x=1", "m", "key", 30)


def test_parse_sse_lines() -> None:
    lines = [
        ": keep-alive\n",
        "\n",
        'data: {"choices":[{"delta":{"content":"<thought>"}}]}\n',
        'data: {"choices":[{"delta":{"content":"你好"}}]}\n',
        'data: {"choices":[{"delta":{}}]}\n',
        'data: {"choices":[{"delta":{"content":"</thought>"}}]}\n',
        "data: [DONE]\n",
        'data: {"choices":[{"delta":{"content":"ignored"}}]}\n',
    ]
    assert parse_sse_lines(lines) == ["<thought>", "你好", "</thought>"]


def test_embedding_client_validation() -> None:
    ep = Endpoint("https://api.example.com/v1", "emb", "key", 10)

    async def fake_ok(endpoint, route, payload):
        assert route == "embeddings"
        n = len(payload["input"])
        return {
            "data": [
                {"index": n - 1 - i, "embedding": [1.0, 0.0, 0.0, 0.0]}
                for i in range(n)
            ]
        }

    client = EmbeddingClient(ep, dimensions=4, request_fn=fake_ok)
    vecs = asyncio.run(client.embed([f"t{i}" for i in range(12)]))
    assert len(vecs) == 12
    assert all(len(v) == 4 for v in vecs)

    async def fake_bad_dim(endpoint, route, payload):
        return {"data": [{"index": 0, "embedding": [1.0, 2.0]}]}

    bad = EmbeddingClient(ep, dimensions=4, request_fn=fake_bad_dim)
    with pytest.raises(ModelAPIError):
        asyncio.run(bad.embed(["oops"]))

    async def fake_zero(endpoint, route, payload):
        return {"data": [{"index": 0, "embedding": [0.0, 0.0, 0.0, 0.0]}]}

    bad2 = EmbeddingClient(ep, dimensions=4, request_fn=fake_zero)
    with pytest.raises(ModelAPIError):
        asyncio.run(bad2.embed(["zero"]))
