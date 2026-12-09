import math
import os
import re
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from tokenizers import Tokenizer

from .extraction import ReportPage

SECTION_NAMES = (
    r"clinical history|clinical indication|history|indications?|technique|comparison|"
    r"findings|impression|conclusions?|assessment|recommendations?|plan"
)
SECTION = re.compile(rf"^(?P<section>{SECTION_NAMES})(?=\s*:|[ \t]*$)", re.I | re.M)
SENTENCE_END = re.compile(r"(?<!\bDr)(?<!\bMr)(?<!\bMs)(?<!vs)(?<!no)[.!?](?=\s|$)", re.I)
EXAM_DATE = re.compile(
    r"^(?:exam(?:ination)? date|study date|date of (?:exam(?:ination)?|study)|performed on)\s*:\s*"
    r"(\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4}|[A-Za-z]+ \d{1,2},? \d{4})",
    re.I | re.M,
)
REPORT_TYPE = re.compile(r"^(?:report type|exam(?:ination)?|study|procedure|modality)\s*:\s*([^\n]{1,100})$", re.I | re.M)
DOCUMENT_PREFIX = "search_document: "


@dataclass(frozen=True)
class Settings:
    target: int = 300
    maximum: int = 500
    overlap: int = 50
    model: str = "nomic-embed-text:v1.5"
    dimensions: int = 768
    batch_size: int = 16
    ollama_url: str = "http://localhost:11434"
    timeout: float = 30

    @classmethod
    def from_env(cls):
        settings = cls(
            target=int(os.getenv("REPORT_CHUNK_TARGET_TOKENS", cls.target)),
            maximum=int(os.getenv("REPORT_CHUNK_MAX_TOKENS", cls.maximum)),
            overlap=int(os.getenv("REPORT_CHUNK_OVERLAP_TOKENS", cls.overlap)),
            model=os.getenv("REPORT_EMBEDDING_MODEL", cls.model),
            dimensions=int(os.getenv("REPORT_EMBEDDING_DIMENSIONS", cls.dimensions)),
            batch_size=int(os.getenv("REPORT_EMBEDDING_BATCH_SIZE", cls.batch_size)),
            ollama_url=os.getenv("OLLAMA_BASE_URL", cls.ollama_url),
            timeout=float(os.getenv("OLLAMA_EMBED_TIMEOUT_SECONDS", cls.timeout)),
        )
        if not 0 <= settings.overlap < settings.target <= settings.maximum <= 500:
            raise ValueError("Invalid report chunk settings.")
        if not 1 <= settings.batch_size <= 64 or settings.dimensions != cls.dimensions or settings.model != cls.model:
            raise ValueError("Invalid report embedding settings.")
        url = urlsplit(settings.ollama_url)
        if (url.scheme != "http" or url.hostname not in {"localhost", "127.0.0.1", "::1"} or
                url.path not in {"", "/"} or url.username or url.password or url.query or url.fragment or
                url.port == 0 or not math.isfinite(settings.timeout) or settings.timeout <= 0):
            raise ValueError("Invalid local Ollama connection settings.")
        return settings


@dataclass(frozen=True)
class ReportChunk:
    text: str
    page_number: int | None
    embedding_input: str


@lru_cache(maxsize=1)
def tokenizer():
    return Tokenizer.from_file(str(Path(__file__).with_name("nomic-tokenizer.json")))


def count_tokens(text: str, *, special_tokens: bool = False) -> int:
    return len(tokenizer().encode(text, add_special_tokens=special_tokens).ids)


def contextual_prefix(context: str, section: str | None, settings: Settings) -> str:
    context = f"{context}; section: {section}" if section else context
    # Keep substantive text in the majority even with small custom chunk sizes.
    limit = min(64, (settings.maximum - settings.overlap - 1) // 2) - count_tokens(DOCUMENT_PREFIX, special_tokens=True)
    if limit <= 0:
        return DOCUMENT_PREFIX
    offsets = tokenizer().encode(context, add_special_tokens=False).offsets
    return DOCUMENT_PREFIX + (context[:offsets[limit - 1][1]] if len(offsets) > limit else context) + "\n"


def section_chunks(text: str, prefix: str, settings: Settings):
    encoding = tokenizer().encode(text, add_special_tokens=False)
    offsets = [start for start, _ in encoding.offsets] + [len(text)]
    word_ids = encoding.word_ids
    size = len(word_ids)
    boundaries = [
        bisect_left(offsets, match.end())
        for match in SENTENCE_END.finditer(text)
    ]
    boundaries.append(size)
    prefix_cost = count_tokens(prefix, special_tokens=True)
    target = max(settings.overlap + 1, settings.target - prefix_cost)
    maximum = settings.maximum - prefix_cost
    start = 0
    while start < size:
        ceiling = min(start + maximum, size)
        goal = min(start + target, ceiling)
        end = boundaries[bisect_right(boundaries, goal) - 1] if boundaries[0] <= goal else start
        if end - start < max(settings.overlap + 1, target // 2):
            next_boundary = bisect_right(boundaries, goal)
            end = boundaries[next_boundary] if next_boundary < len(boundaries) and boundaries[next_boundary] <= ceiling else goal
        while end > start:
            whole_word = end == size or word_ids[end] != word_ids[end - 1]
            chunk = text[offsets[start]:offsets[end]].strip()
            if whole_word and chunk and count_tokens(prefix + chunk, special_tokens=True) <= settings.maximum:
                break
            end -= 1
        else:
            raise ValueError("Could not fit extracted text within the token limit.")
        yield chunk
        if end == size:
            break
        start = max(start + 1, end - settings.overlap)
        while start < end and word_ids[start] == word_ids[start - 1]:
            start += 1


def chunk_report(file_type: str, pages: list[ReportPage], settings: Settings) -> list[ReportChunk]:
    text = "\n\n".join(page.text for page in pages)
    report_type = REPORT_TYPE.search(text)
    date = EXAM_DATE.search(text)
    context = f"Report type: {report_type[1] if report_type else file_type.upper()}"
    if date:
        context += f"; examination date: {date[1]}"
    headings = list(SECTION.finditer(text))
    if count_tokens(text) < settings.target:
        prefix = contextual_prefix(context, headings[0]["section"] if len(headings) == 1 else None, settings)
        if count_tokens(prefix + text, special_tokens=True) > settings.maximum:
            prefix = DOCUMENT_PREFIX
        if count_tokens(prefix + text, special_tokens=True) <= settings.maximum:
            return [ReportChunk(text, pages[0].number, prefix + text)]

    chunks = []
    heading = None
    for page in pages:
        boundaries = list(SECTION.finditer(page.text))
        starts = sorted({0, *(match.start() for match in boundaries)})
        headings_at = {match.start(): match["section"] for match in boundaries}
        for start, end in zip(starts, starts[1:] + [len(page.text)]):
            heading = headings_at.get(start, heading)
            section = page.text[start:end].strip()
            prefix = contextual_prefix(context, heading, settings)
            chunks.extend(
                ReportChunk(chunk, page.number, prefix + chunk)
                for chunk in section_chunks(section, prefix, settings)
            )
    return chunks
