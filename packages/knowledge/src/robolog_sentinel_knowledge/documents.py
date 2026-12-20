"""Bounded PDF/text ingestion with explicit page provenance and optional native OCR."""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import importlib
import io
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Literal

from pydantic import Field

from robolog_sentinel_schemas.models import Sha256, StrictModel

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_PAGES = 100
MAX_TEXT_CHARS = 200_000


class SourcePage(StrictModel):
    page: int = Field(ge=1)
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)
    method: Literal["text", "ocr", "empty"]


class DocumentSource(StrictModel):
    file_hash: Sha256
    media_type: Literal["application/pdf", "text/plain", "text/markdown"]
    pages: list[SourcePage] = Field(default_factory=list, max_length=MAX_PAGES)
    extraction_version: str = "1.0.0"
    ocr_language: str | None = None


@dataclass(frozen=True)
class ExtractedDocument:
    content: str
    source: DocumentSource


class DocumentRuntimeUnavailable(RuntimeError):
    pass


def decode_file(encoded: str) -> bytes:
    try:
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("file_base64 is not valid base64") from exc
    if not data or len(data) > MAX_FILE_BYTES:
        raise ValueError("document must contain 1 byte..10 MiB")
    return data


def _ocr(pdf: Path, page: int, directory: Path, language: str) -> str:
    if language not in {"eng", "chi_sim+eng"}:
        raise ValueError("unsupported OCR language")
    if shutil.which("pdftoppm") is None or shutil.which("tesseract") is None:
        raise DocumentRuntimeUnavailable(
            "OCR requires Poppler and Tesseract with the selected language data"
        )
    prefix = directory / f"page-{page}"
    try:
        subprocess.run(
            [
                "pdftoppm",
                "-f",
                str(page),
                "-l",
                str(page),
                "-scale-to",
                "1800",
                "-png",
                "-singlefile",
                str(pdf),
                str(prefix),
            ],
            check=True,
            capture_output=True,
            timeout=30,
        )
        result = subprocess.run(
            ["tesseract", str(prefix) + ".png", "stdout", "-l", language, "--psm", "6"],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"OCR timed out on page {page}") from exc
    except subprocess.CalledProcessError as exc:
        raise DocumentRuntimeUnavailable(
            f"PDF renderer/OCR failed on page {page}; check language data and input"
        ) from exc
    return result.stdout.strip()


def extract_document(
    data: bytes,
    *,
    media_type: Literal["application/pdf", "text/plain", "text/markdown"],
    use_ocr: bool = True,
    ocr_language: str = "chi_sim+eng",
) -> ExtractedDocument:
    if not data or len(data) > MAX_FILE_BYTES:
        raise ValueError("document must contain 1 byte..10 MiB")
    source = DocumentSource(file_hash=hashlib.sha256(data).hexdigest(), media_type=media_type)
    if media_type != "application/pdf":
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError("text documents must use UTF-8") from exc
    else:
        if not data.startswith(b"%PDF-"):
            raise ValueError("document is not a PDF")
        try:
            library = importlib.import_module("pypdf")
        except ImportError as exc:
            raise DocumentRuntimeUnavailable("PDF ingestion requires the documents extra") from exc
        try:
            reader = library.PdfReader(io.BytesIO(data), strict=True)
            if reader.is_encrypted:
                raise ValueError("encrypted PDFs must be decrypted before import")
            if len(reader.pages) > MAX_PAGES:
                raise ValueError("PDF exceeds the 100-page limit")
            parts = []
            next_line = 1
            size = 0
            readable = False
            with tempfile.TemporaryDirectory(prefix="robolog-pdf-") as temporary:
                directory = Path(temporary)
                pdf = directory / "input.pdf"
                pdf.write_bytes(data)
                for number, page in enumerate(reader.pages, 1):
                    content = (page.extract_text() or "").strip()
                    method: Literal["text", "ocr", "empty"] = "text"
                    if not content:
                        if use_ocr:
                            content = _ocr(pdf, number, directory, ocr_language)
                            method = "ocr" if content else "empty"
                            source.ocr_language = ocr_language
                        elif (
                            page.get_contents() is not None
                            and page.get_contents().get_data().strip()
                        ):
                            raise ValueError(f"page {number} contains a scanned image; enable OCR")
                        else:
                            method = "empty"
                    readable = readable or bool(content)
                    part = f"# PDF page {number}" + ("\n" + content if content else "")
                    size += len(part) + 2
                    if size > MAX_TEXT_CHARS:
                        raise ValueError("extracted document exceeds 200000 characters")
                    count = len(part.splitlines())
                    source.pages.append(
                        SourcePage(
                            page=number,
                            line_start=next_line,
                            line_end=next_line + count - 1,
                            method=method,
                        )
                    )
                    parts.append(part)
                    next_line += count + 1
            if not readable:
                raise ValueError("PDF contains no readable text")
            text = "\n\n".join(parts)
        except (ValueError, DocumentRuntimeUnavailable):
            raise
        except Exception as exc:
            raise ValueError("PDF cannot be parsed") from exc
    if not text.strip() or len(text) > MAX_TEXT_CHARS:
        raise ValueError("extracted text must contain 1..200000 characters")
    return ExtractedDocument(text, source)


class DocumentImporter:
    def __init__(self) -> None:
        self._gate = asyncio.Semaphore(1)
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="document-import")

    async def extract(
        self,
        data: bytes,
        *,
        media_type: Literal["application/pdf", "text/plain", "text/markdown"],
        use_ocr: bool = True,
        ocr_language: str = "chi_sim+eng",
    ) -> ExtractedDocument:
        async with self._gate:
            return await asyncio.get_running_loop().run_in_executor(
                self._executor,
                partial(
                    extract_document,
                    data,
                    media_type=media_type,
                    use_ocr=use_ocr,
                    ocr_language=ocr_language,
                ),
            )

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
