"""PDF text extraction with OCR fallback for scanned regulatory documents."""

from __future__ import annotations

import io
import logging
from dataclasses import dataclass

from pypdf import PdfReader

logger = logging.getLogger(__name__)

MIN_EXTRACTED_CHARS = 40
MAX_OCR_PAGES = 15


@dataclass
class DocumentTextResult:
    """Result of extracting text from a document."""

    text: str
    page_count: int
    ocr_used: bool = False
    needs_manual_review: bool = False
    error: str | None = None


def _ocr_pdf_bytes(pdf_bytes: bytes) -> str:
    """Attempt OCR on PDF bytes using pdf2image + pytesseract."""
    try:
        import pytesseract
        from pdf2image import convert_from_bytes
    except ImportError as exc:
        raise RuntimeError(f"OCR libraries unavailable: {exc}") from exc

    images = convert_from_bytes(pdf_bytes, first_page=1, last_page=MAX_OCR_PAGES)
    pages_text: list[str] = []
    for idx, image in enumerate(images, start=1):
        page_text = pytesseract.image_to_string(image).strip()
        if page_text:
            pages_text.append(f"[Page {idx} - OCR]\n{page_text}")
    return "\n\n".join(pages_text)


def extract_text_from_pdf(
    pdf_bytes: bytes,
    max_chars: int = 80000,
) -> DocumentTextResult:
    """Extract text from PDF bytes, falling back to OCR if scanned."""
    if not pdf_bytes:
        return DocumentTextResult(
            text="",
            page_count=0,
            needs_manual_review=True,
            error="Empty document bytes.",
        )

    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
    except Exception as exc:
        logger.warning("Failed to parse PDF with pypdf: %s", exc)
        return DocumentTextResult(
            text="",
            page_count=0,
            needs_manual_review=True,
            error=f"PDF parse error: {exc}",
        )

    page_count = len(reader.pages)
    extracted_pages: list[str] = []
    for idx, page in enumerate(reader.pages, start=1):
        try:
            page_text = (page.extract_text() or "").strip()
        except Exception as exc:
            logger.debug("Failed to extract text from page %d: %s", idx, exc)
            page_text = ""
        if page_text:
            extracted_pages.append(f"[Page {idx}]\n{page_text}")

    combined_text = "\n\n".join(extracted_pages).strip()
    if len(combined_text) >= MIN_EXTRACTED_CHARS:
        return DocumentTextResult(
            text=combined_text[:max_chars],
            page_count=page_count,
            ocr_used=False,
            needs_manual_review=False,
        )

    # Scanned PDF or image-only PDF: attempt OCR fallback
    logger.info("Extracted text too short (%d chars); attempting OCR fallback.", len(combined_text))
    try:
        ocr_text = _ocr_pdf_bytes(pdf_bytes).strip()
        if len(ocr_text) >= MIN_EXTRACTED_CHARS:
            return DocumentTextResult(
                text=ocr_text[:max_chars],
                page_count=page_count,
                ocr_used=True,
                needs_manual_review=False,
            )
        return DocumentTextResult(
            text=ocr_text,
            page_count=page_count,
            ocr_used=True,
            needs_manual_review=True,
            error="Scanned PDF yielded insufficient text even after OCR; manual review required.",
        )
    except Exception as ocr_exc:
        logger.warning("OCR fallback failed: %s", ocr_exc)
        return DocumentTextResult(
            text=combined_text,
            page_count=page_count,
            ocr_used=False,
            needs_manual_review=True,
            error=f"Scanned PDF detected and OCR failed ({ocr_exc}); manual review required.",
        )
