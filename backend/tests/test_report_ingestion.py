import io
import json
import os
import unittest
from contextlib import nullcontext
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

import psycopg
import pymupdf
from docx import Document
from fastapi.testclient import TestClient
from PIL import Image

from app.auth import DEMO_DOCTOR_ID, current_user
from app.database import connect
from app.ingestion.chunking import ReportChunk, Settings, chunk_report, count_tokens, tokenizer
from app.ingestion.embeddings import EmbeddingError, embed_chunks, embed_query
from app.ingestion.extraction import ExtractionError, ReportPage, extract_report
from app.ingestion.pipeline import process_report
from app.ingestion.persistence import report_vector_dimensions, save_report_chunks
from app.main import app
from app.services import object_storage


def pdf_bytes(*texts):
    with pymupdf.open() as document:
        for text in texts:
            page = document.new_page()
            page.insert_text((72, 72), text)
        return document.tobytes()


def docx_bytes():
    document = Document()
    document.add_heading("Findings", 1)
    document.add_paragraph("  No    opacity. ")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Right base"
    table.cell(0, 1).text = "3.5 mm"
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


class ExtractionTests(unittest.TestCase):
    def test_pdf_pages_and_repeated_metadata(self):
        kind, pages = extract_report(pdf_bytes(
            "MRN: synthetic\nFindings: No opacity at the right base.\nPage 1 of 2",
            "MRN: synthetic\nImpression: No interval change.\nPage 2 of 2",
        ))
        self.assertEqual(kind, "pdf")
        self.assertEqual([page.number for page in pages], [1, 2])
        self.assertEqual(pages[0].text, "Findings: No opacity at the right base.")
        self.assertEqual(pages[1].text, "Impression: No interval change.")

    def test_docx_body_and_table(self):
        kind, pages = extract_report(docx_bytes())
        self.assertEqual(kind, "docx")
        self.assertEqual(pages, [ReportPage("Findings\nNo opacity.\nRight base | 3.5 mm", None)])

    def test_empty_corrupt_unsupported_and_scanned_are_errors(self):
        picture = io.BytesIO()
        Image.new("RGB", (8, 8), "white").save(picture, format="PNG")
        with pymupdf.open() as document:
            page = document.new_page()
            page.insert_image(pymupdf.Rect(10, 10, 90, 90), stream=picture.getvalue())
            scanned = document.tobytes()
        for payload, message in [
            (b"", "empty"), (b"%PDF-invalid", "corrupted"), (b"hello", "Unsupported"),
            (pdf_bytes(""), "no extractable text"), (scanned, "OCR"),
        ]:
            with self.subTest(message=message), self.assertRaisesRegex(ExtractionError, message):
                extract_report(payload)


class ChunkingTests(unittest.TestCase):
    def test_short_report_is_one_chunk_with_context_only_in_embedding(self):
        text = "Exam: CT chest\nExam date: 2026-12-09\nFindings: No focal opacity."
        result = chunk_report("pdf", [ReportPage(text, 1), ReportPage("Signed.", 2)], Settings())
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].text, text + "\n\nSigned.")
        self.assertEqual(result[0].page_number, 1)
        self.assertTrue(result[0].embedding_input.startswith("search_document: "))
        self.assertIn("Report type: CT chest; examination date: 2026-12-09", result[0].embedding_input)

    def test_section_boundaries_and_embedding_token_cap(self):
        findings = " ".join([f"No change in the right basal nodule measuring {i}.5 mm." for i in range(160)])
        pages = [ReportPage("Findings: " + findings, 3), ReportPage("Impression: No acute change.", 4)]
        result = chunk_report("pdf", pages, Settings())
        self.assertGreater(len(result), 3)
        self.assertTrue(all(count_tokens(chunk.embedding_input, special_tokens=True) <= 500 for chunk in result))
        self.assertTrue(all(chunk.text.endswith(".") for chunk in result))
        self.assertTrue(all(chunk.page_number == 3 for chunk in result[:-1]))
        self.assertEqual(result[-1].page_number, 4)
        self.assertEqual(result[-1].text, "Impression: No acute change.")
        self.assertIn("section: Findings", result[0].embedding_input)

    def test_overlap_and_long_sentence(self):
        source = " ".join(["right", "lung", "measures", "five", "units", "without", "change"] * 130)
        chunks = chunk_report("docx", [ReportPage(source, None)], Settings())
        first, second = (tokenizer().encode(chunk.text, add_special_tokens=False).ids for chunk in chunks[:2])
        self.assertEqual(first[-50:], second[:50])
        self.assertTrue(all(count_tokens(chunk.embedding_input, special_tokens=True) <= 500 for chunk in chunks))


class EmbeddingTests(unittest.TestCase):
    @staticmethod
    def response(status, vectors=None):
        response = Mock(status=status)
        response.read.return_value = json.dumps({"embeddings": vectors}).encode()
        return response

    def test_batches_and_query_prefix(self):
        connection = Mock()
        connection.getresponse.side_effect = [
            self.response(200, [[float(i)] * 768 for i in range(16)]),
            self.response(200, [[1.0] * 768]),
            self.response(200, [[1.0] * 768]),
        ]
        chunks = [ReportChunk("text", None, f"search_document: context {i}") for i in range(17)]
        with patch("app.ingestion.embeddings.HTTPConnection", return_value=connection) as connect_http:
            vectors = embed_chunks(chunks, Settings())
            self.assertEqual(len(embed_query("What changed?", Settings())), 768)
        connect_http.assert_called_with("localhost", 11434, timeout=30)
        requests = [json.loads(call.args[2]) for call in connection.request.call_args_list]
        self.assertEqual([len(payload["input"]) for payload in requests], [16, 1, 1])
        self.assertEqual(requests[0]["model"], "nomic-embed-text:v1.5")
        self.assertEqual(requests[0]["dimensions"], 768)
        self.assertFalse(requests[0]["truncate"])
        self.assertEqual(requests[0]["input"][0], "search_document: context 0")
        self.assertEqual(requests[-1]["input"], ["search_query: What changed?"])
        self.assertEqual([len(vector) for vector in vectors], [768] * 17)
        self.assertEqual(vectors[1][0], 1.0)

    def test_wrong_dimensions_and_transient_retry(self):
        connection = Mock()
        connection.getresponse.side_effect = [TimeoutError(), self.response(429), self.response(200, [[1.0]])]
        with (
            patch("app.ingestion.embeddings.HTTPConnection", return_value=connection),
            patch("app.ingestion.embeddings.time.sleep") as sleep,
            self.assertRaisesRegex(EmbeddingError, "768-dimensional"),
        ):
            embed_chunks([ReportChunk("text", None, "search_document: text")], Settings())
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(connection.request.call_count, 3)

    def test_missing_model_is_not_retried(self):
        connection = Mock()
        connection.getresponse.return_value = self.response(404)
        with (
            patch("app.ingestion.embeddings.HTTPConnection", return_value=connection),
            self.assertRaisesRegex(EmbeddingError, "nomic-embed-text:v1.5 is unavailable"),
        ):
            embed_query("Synthetic test", Settings())
        connection.request.assert_called_once()

    def test_extraction_and_embedding_failures_never_persist(self):
        with (
            patch("app.ingestion.pipeline.save_report_chunks") as save,
            patch("app.ingestion.pipeline.report_vector_dimensions", return_value=768),
        ):
            self.assertEqual(process_report(uuid4(), lambda: b"")["stage"], "extraction")
            with patch("app.ingestion.pipeline.embed_chunks", side_effect=EmbeddingError("fixture")):
                result = process_report(uuid4(), docx_bytes)
            self.assertEqual((result["status"], result["stage"], result["retryable"]), ("failed", "embedding", True))
            save.assert_not_called()

    def test_schema_mismatch_stops_before_embedding(self):
        with (
            patch.dict(os.environ, {"REPORT_EMBEDDING_DIMENSIONS": "768"}),
            patch("app.ingestion.pipeline.report_vector_dimensions", return_value=1536),
            patch("app.ingestion.pipeline.embed_chunks") as embed,
        ):
            result = process_report(uuid4(), docx_bytes)
            self.assertEqual(result["stage"], "database")
            self.assertIn("vector(1536)", result["error"])
            embed.assert_not_called()


@unittest.skipUnless(os.getenv("RUN_NEON_INGESTION_TESTS") == "1", "requires Neon test access")
class NeonIngestionTests(unittest.TestCase):
    def test_upload_and_retry_are_atomic_and_idempotent(self):
        dimensions = 768
        self.assertEqual(report_vector_dimensions(), dimensions)
        config = patch.dict(os.environ, {"REPORT_EMBEDDING_DIMENSIONS": str(dimensions)})
        config.start()
        self.addCleanup(config.stop)
        tag = uuid4().hex
        with connect() as db:
            patient = db.execute(
                """INSERT INTO public.patients
                   (first_name,last_name,age,sex,email,phone_number,assigned_doctor,created_on,owner_id)
                   VALUES ('Synthetic',%s,40,'F','synthetic@example.com','555-0100','Utkarsh Singh',now(),%s)
                   RETURNING id""", (tag, DEMO_DOCTOR_ID),
            ).fetchone()[0]
        app.dependency_overrides[current_user] = lambda: DEMO_DOCTOR_ID
        base = f"/api/patients/{patient}/reports"
        try:
            with TestClient(app) as client:
                with patch("app.ingestion.pipeline.embed_chunks", side_effect=EmbeddingError("fixture")):
                    response = client.post(base, files=[
                        ("files", ("report1.docx", pdf_bytes("Findings: Synthetic test."), "application/octet-stream")),
                        ("files", ("report2.pdf", b"%PDF-invalid", "application/pdf")),
                        ("files", ("report3.docx", b"unsupported", "application/octet-stream")),
                    ])
                self.assertEqual(response.status_code, 201)
                retryable, corrupt, rejected = response.json()
                self.assertEqual(retryable["file_type"], "pdf")
                self.assertEqual(retryable["processing"]["stage"], "embedding")
                self.assertEqual(corrupt["processing"]["stage"], "extraction")
                self.assertEqual(rejected["processing"]["status"], "rejected")
                report_id = UUID(retryable["report_id"])
                with connect() as db:
                    self.assertEqual(db.execute(
                        "SELECT count(*) FROM public.report_chunks WHERE report_id = %s", (report_id,),
                    ).fetchone()[0], 0)
                retry = f"{base}/{report_id}/retry-ingestion"
                vectors = lambda chunks, settings: [[0.25] * settings.dimensions for _ in chunks]
                embedding_client = (
                    nullcontext() if os.getenv("RUN_OLLAMA_INGESTION_TESTS") == "1"
                    else patch("app.ingestion.pipeline.embed_chunks", side_effect=vectors)
                )
                with embedding_client:
                    indexed_upload = client.post(base, files={"files": ("report4.docx", docx_bytes())})
                    self.assertEqual(indexed_upload.status_code, 201)
                    indexed_report = indexed_upload.json()[0]
                    self.assertEqual(indexed_report["processing"]["status"], "indexed", indexed_report["processing"])
                    for _ in range(2):
                        processing = client.post(retry).json()["processing"]
                        self.assertEqual(processing["status"], "indexed", processing)
                with self.assertRaises(psycopg.DataError):
                    save_report_chunks(
                        report_id, [ReportChunk("Partial replacement", 1, "text"), ReportChunk("Invalid", 1, "text")],
                        [[0.25] * dimensions, [0.25] * (dimensions - 1)],
                    )
                with connect() as db:
                    self.assertEqual(db.execute(
                        """SELECT chunk_index, page_number, vector_dims(embedding), chunk_text
                           FROM public.report_chunks WHERE report_id = %s""", (report_id,),
                    ).fetchall(), [(0, 1, dimensions, "Findings: Synthetic test.")])
                    self.assertEqual(db.execute(
                        "SELECT page_number, vector_dims(embedding) FROM public.report_chunks WHERE report_id = %s",
                        (indexed_report["report_id"],),
                    ).fetchall(), [(None, dimensions)])
        finally:
            app.dependency_overrides.pop(current_user, None)
            with connect() as db:
                keys = db.execute("SELECT storage_key FROM public.reports WHERE patient_id = %s", (patient,)).fetchall()
                if keys:
                    storage = object_storage()
                    for (key,) in keys:
                        storage.delete_object(Bucket="reports", Key=key)
                db.execute("DELETE FROM public.reports WHERE patient_id = %s", (patient,))
                db.execute("DELETE FROM public.patients WHERE id = %s AND last_name = %s", (patient, tag))
