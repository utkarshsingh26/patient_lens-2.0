import json
import math
import random
import time
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from urllib.parse import urlsplit

from .chunking import ReportChunk, Settings


class EmbeddingError(RuntimeError):
    pass


def request_batch(inputs: list[str], settings: Settings) -> list[list[float]]:
    url = urlsplit(settings.ollama_url)
    body = json.dumps({
        "model": settings.model, "input": inputs, "dimensions": settings.dimensions, "truncate": False,
    })
    for attempt in range(3):
        try:
            with closing(HTTPConnection(url.hostname, url.port, timeout=settings.timeout)) as connection:
                connection.request("POST", "/api/embed", body, {"Content-Type": "application/json"})
                response = connection.getresponse()
                status = response.status
                if status == 200:
                    try:
                        vectors = json.loads(response.read())["embeddings"]
                    except (ValueError, KeyError, TypeError):
                        raise EmbeddingError("Ollama returned an invalid embedding response.") from None
                    break
                if status == 404:
                    raise EmbeddingError(f"Ollama model {settings.model} is unavailable. Check the local model and retry.")
                if status not in {408, 429} and status < 500:
                    raise EmbeddingError(f"Ollama rejected the embedding request (HTTP {status}).")
        except (OSError, HTTPException):
            pass

        if attempt == 2:
            raise EmbeddingError("Could not get embeddings from local Ollama. Check that it is running and retry indexing.")
        time.sleep(2**attempt + random.random() / 2)

    if not isinstance(vectors, list) or len(vectors) != len(inputs) or any(
        not isinstance(vector, list) or len(vector) != Settings.dimensions
        or any(type(value) not in {int, float} or not math.isfinite(value) for value in vector)
        for vector in vectors
    ):
        raise EmbeddingError("Ollama returned invalid vectors. Expected one 768-dimensional vector per input.")
    return vectors


def embed_chunks(chunks: list[ReportChunk], settings: Settings) -> list[list[float]]:
    vectors = []
    for start in range(0, len(chunks), settings.batch_size):
        batch = chunks[start:start + settings.batch_size]
        vectors.extend(request_batch([chunk.embedding_input for chunk in batch], settings))
    return vectors


def embed_query(query: str, settings: Settings) -> list[float]:
    if not query.strip():
        raise ValueError("Search query cannot be empty.")
    return request_batch([f"search_query: {query.strip()}"], settings)[0]
