"""OpenAI-compatible Embedding client with strict batch and vector validation."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
import math
from typing import Any

from m_agent.adapters.config import Endpoint
from m_agent.adapters.http_json import ModelAPIError, post_json


class EmbeddingClient:
    """Calls /embeddings in batches of 10 with dimension and finiteness checks."""

    def __init__(
        self,
        endpoint: Endpoint,
        *,
        dimensions: int = 1024,
        request_fn: Callable[[Endpoint, str, dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
    ) -> None:
        if type(dimensions) is not int or not 1 <= dimensions <= 4096:
            raise ValueError("Embedding dimensions must be in 1..4096")
        self.endpoint = endpoint
        self.dimensions = dimensions
        self._request_fn = request_fn if request_fn is not None else post_json

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if (
            not isinstance(texts, list)
            or not 1 <= len(texts) <= 2048
            or any(
                not isinstance(s, str) or not s.strip() or len(s.encode("utf-8")) > 65536
                for s in texts
            )
        ):
            raise ValueError("Nonempty text batch required")

        output: list[list[float]] = []
        for start in range(0, len(texts), 10):
            batch = texts[start : start + 10]
            data = await self._request_fn(
                self.endpoint,
                "embeddings",
                {
                    "model": self.endpoint.model,
                    "input": batch,
                    "dimensions": self.dimensions,
                    "encoding_format": "float",
                },
            )
            try:
                rows_raw = data["data"]
                if not isinstance(rows_raw, list) or len(rows_raw) != len(batch):
                    raise ValueError("row count mismatch")
                if any(not isinstance(row, dict) or type(row.get("index")) is not int for row in rows_raw):
                    raise ValueError("invalid row")
                rows = sorted(rows_raw, key=lambda item: item["index"])
                if [row["index"] for row in rows] != list(range(len(batch))):
                    raise ValueError("index mismatch")
                for row in rows:
                    vector = row["embedding"]
                    if (
                        not isinstance(vector, list)
                        or len(vector) != self.dimensions
                        or any(type(v) not in (int, float) or not math.isfinite(v) for v in vector)
                        or not 0 < math.hypot(*vector) < math.inf
                    ):
                        raise ValueError("invalid vector")
                    output.append([float(v) for v in vector])
            except (ValueError, KeyError, TypeError, OverflowError):
                raise ModelAPIError("Invalid embedding response") from None
        return output
