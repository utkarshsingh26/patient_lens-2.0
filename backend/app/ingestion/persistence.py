from uuid import UUID

from pgvector.psycopg import register_vector
from pgvector import Vector

from ..database import connect
from .chunking import ReportChunk


def report_vector_dimensions() -> int | None:
    with connect() as db:
        row = db.execute(
            """SELECT atttypmod FROM pg_attribute
               WHERE attrelid = to_regclass('public.report_chunks')
                 AND attname = 'embedding' AND NOT attisdropped
                 AND atttypid = to_regtype('vector')"""
        ).fetchone()
    return row[0] if row else None


def save_report_chunks(report_id: UUID, chunks: list[ReportChunk], embeddings: list[list[float]]) -> int:
    rows = [
        (report_id, index, chunk.text, Vector(vector), chunk.page_number)
        for index, (chunk, vector) in enumerate(zip(chunks, embeddings, strict=True))
    ]
    if not rows:
        raise ValueError("A report must have at least one chunk.")
    with connect() as db:
        register_vector(db)
        db.execute("SELECT 1 FROM public.reports WHERE id = %s FOR UPDATE", (report_id,))
        with db.cursor() as cursor:
            cursor.executemany(
                """INSERT INTO public.report_chunks (report_id, chunk_index, chunk_text, embedding, page_number)
                   VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (report_id, chunk_index) DO UPDATE
                   SET chunk_text = EXCLUDED.chunk_text, embedding = EXCLUDED.embedding,
                       page_number = EXCLUDED.page_number""",
                rows,
            )
        db.execute(
            "DELETE FROM public.report_chunks WHERE report_id = %s AND chunk_index >= %s",
            (report_id, len(rows)),
        )
    return len(rows)
