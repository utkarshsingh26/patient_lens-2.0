import logging
from collections.abc import Callable
from uuid import UUID

import psycopg
from botocore.exceptions import BotoCoreError, ClientError

from .chunking import Settings, chunk_report
from .embeddings import EmbeddingError, embed_chunks
from .extraction import ExtractionError, extract_report
from .persistence import report_vector_dimensions, save_report_chunks

logger = logging.getLogger(__name__)


def process_report(report_id: UUID, read_document: Callable[[], bytes]) -> dict:
    try:
        settings = Settings.from_env()
    except ValueError:
        return {"status": "failed", "stage": "configuration", "error": "Report indexing settings are invalid.",
                "retryable": True}
    stage = "storage"
    try:
        file_type, pages = extract_report(read_document())
        stage = "chunking"
        chunks = chunk_report(file_type, pages, settings)
        stage = "database"
        dimensions = report_vector_dimensions()
        if dimensions is None or (dimensions > 0 and dimensions != settings.dimensions):
            expected = f"vector({settings.dimensions})"
            found = f"vector({dimensions})" if dimensions else "no compatible vector column"
            return {"status": "failed", "stage": stage,
                    "error": f"Report indexing expects {expected}, but report_chunks.embedding has {found}.",
                    "retryable": True}
        stage = "embedding"
        embeddings = embed_chunks(chunks, settings)
        stage = "database"
        count = save_report_chunks(report_id, chunks, embeddings)
    except (ClientError, BotoCoreError):
        return {"status": "failed", "stage": "storage", "error": "Could not read the saved report.",
                "retryable": True}
    except ExtractionError as exc:
        return {"status": "failed", "stage": "extraction", "error": str(exc), "retryable": False}
    except EmbeddingError as exc:
        return {"status": "failed", "stage": "embedding", "error": str(exc), "retryable": True}
    except (ValueError, RuntimeError, OSError, psycopg.Error) as exc:
        logger.warning("Report indexing failed at %s (%s, SQLSTATE %s)", stage,
                       type(exc).__name__, getattr(exc, "sqlstate", None))
        return {"status": "failed", "stage": stage, "error": "Could not finish indexing the report.",
                "retryable": stage != "chunking"}
    return {"status": "indexed", "chunk_count": count, "retryable": False}
