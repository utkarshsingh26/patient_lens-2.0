import io
import re
from collections import Counter
from dataclasses import dataclass
from threading import Lock
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile

import pymupdf
from docx import Document
from docx.table import Table


class ExtractionError(ValueError):
    pass


@dataclass(frozen=True)
class ReportPage:
    text: str
    number: int | None


PDF_LOCK = Lock()
PAGE_MARKER = re.compile(r"^(?:page\s+\d+(?:\s*(?:of|/)\s*\d+)?|\d+\s*/\s*\d+)$", re.I)
ADMIN_LINE = re.compile(r"^(?:patient(?:\s+name)?|mrn|medical record|accession|printed|generated|fax)\s*:", re.I)
REPORT_BANNER = re.compile(r"^(?:(?:radiology|imaging|diagnostic imaging|laboratory) report|confidential)$", re.I)
DOCX_MEMBERS = {"[Content_Types].xml", "word/document.xml"}
DOCX_MAIN_TYPE = b"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"


def identify_report(file: BinaryIO) -> str:
    try:
        header = file.read(1024)
        if header.lstrip().startswith(b"%PDF-"):
            return "pdf"
        if header.startswith(b"PK\x03\x04"):
            file.seek(0)
            with ZipFile(file) as archive:
                if DOCX_MEMBERS <= set(archive.namelist()):
                    manifest = archive.getinfo("[Content_Types].xml")
                    if manifest.file_size <= 1024 * 1024 and DOCX_MAIN_TYPE in archive.read(manifest):
                        return "docx"
    except (BadZipFile, OSError, RuntimeError, ValueError):
        pass
    finally:
        file.seek(0)
    raise ExtractionError("Unsupported or invalid report. Upload a PDF or DOCX file.")


def clean_lines(text: str) -> list[str]:
    text = text.replace("\u00ad", "").replace("\u200b", "").replace("\ufeff", "")
    return [line for raw in text.splitlines() if (line := " ".join(raw.split()))]


def clean_pdf_pages(pages: list[list[str]]) -> list[ReportPage]:
    edge_lines = []
    for lines in pages:
        edges = lines[:2] + lines[-2:]
        edge_lines.append({line for line in edges if ADMIN_LINE.match(line) or REPORT_BANNER.match(line)})
    repeated = {line for line, count in Counter(line for edges in edge_lines for line in edges).items() if count > 1}
    return [
        ReportPage("\n".join(
            line for index, line in enumerate(lines)
            if not ((index < 2 or index >= len(lines) - 2) and
                    (PAGE_MARKER.match(line) or line in repeated))
        ), number)
        for number, lines in enumerate(pages, 1)
    ]


def extract_pdf(data: bytes) -> list[ReportPage]:
    # PyMuPDF does not support concurrent calls from multiple threads.
    with PDF_LOCK, pymupdf.open(stream=data, filetype="pdf") as document:
        if document.needs_pass:
            raise ExtractionError("The PDF is password-protected.")
        pages = []
        scanned = []
        for page in document:
            lines = clean_lines(page.get_text(sort=True))
            content = [
                line for i, line in enumerate(lines)
                if not ((i < 2 or i >= len(lines) - 2) and (
                    PAGE_MARKER.match(line) or ADMIN_LINE.match(line) or REPORT_BANNER.match(line)
                ))
            ]
            if not content and page.get_image_info():
                scanned.append(page.number + 1)
            pages.append(lines)
        if scanned:
            raise ExtractionError("The PDF contains image-only pages. OCR is needed before it can be indexed.")
    return clean_pdf_pages(pages)


def extract_docx(data: bytes) -> list[ReportPage]:
    with ZipFile(io.BytesIO(data)) as archive:
        if sum(entry.file_size for entry in archive.infolist()) > 100 * 1024 * 1024:
            raise ExtractionError("The expanded DOCX is too large to process.")
    document = Document(io.BytesIO(data))
    blocks = []
    for block in document.iter_inner_content():
        if isinstance(block, Table):
            blocks.extend(" | ".join(cell.text for cell in row.cells) for row in block.rows)
        else:
            blocks.append(block.text)
    pages = [ReportPage("\n".join(clean_lines("\n".join(blocks))), None)]
    if not pages[0].text and document.inline_shapes:
        raise ExtractionError("The DOCX contains images without extractable text. OCR is needed before it can be indexed.")
    return pages


def extract_report(data: bytes) -> tuple[str, list[ReportPage]]:
    if not data:
        raise ExtractionError("The report is empty.")
    file_type = identify_report(io.BytesIO(data))
    try:
        pages = extract_pdf(data) if file_type == "pdf" else extract_docx(data)
    except ExtractionError:
        raise
    except Exception:
        # Third-party parser exceptions can include document data.
        raise ExtractionError("The report could not be read. The document may be corrupted.") from None
    pages = [page for page in pages if page.text.strip()]
    if not pages:
        raise ExtractionError("The report has no extractable text.")
    return file_type, pages
