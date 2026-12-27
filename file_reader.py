"""
Document/image ingestion for uploads and workspace file-reading tools.

Supported today:
    .txt, .md            -> read directly
    .pdf                  -> PyPDF2 text extraction
    .docx                 -> python-docx paragraph extraction
    .png/.jpg/.jpeg/.bmp  -> OCR via pytesseract, IF Tesseract OCR is
                             installed on the machine; otherwise we
                             still store the image and tell the model
                             it received an image it can't read text
                             from yet, rather than failing the upload.
    scanned .pdf          -> no OCR; reports when no embedded text exists.

Every extractor is defensive: a broken/unsupported file never crashes
the upload endpoint, it just returns a short explanatory string that
gets shown to the user and (optionally) handed to the LLM.
"""

from __future__ import annotations

import os
from io import BytesIO

MAX_EXTRACT_CHARS = 12000

TEXT_EXTENSIONS = {".txt", ".md", ".csv", ".log", ".json"}
PDF_EXTENSIONS = {".pdf"}
DOCX_EXTENSIONS = {".docx"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp"}


def _truncate(text: str) -> str:
    text = (text or "").strip()
    if len(text) > MAX_EXTRACT_CHARS:
        return text[:MAX_EXTRACT_CHARS] + "\n\n[...truncated]"
    return text


def _extract_txt(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return fh.read(MAX_EXTRACT_CHARS)


def _extract_pdf(source) -> str:
    try:
        from PyPDF2 import PdfReader
        from PyPDF2.errors import FileNotDecryptedError, PdfReadError, PdfStreamError
    except ImportError:
        return "(PDF reading requires PyPDF2 - run: pip install PyPDF2)"

    try:
        reader = PdfReader(source)
        pages = []
        for page in reader.pages:
            pages.append(page.extract_text() or "")
        text = "\n".join(pages).strip()
        if not text:
            return "(No extractable text found in this PDF. Scanned PDFs require OCR.)"
        return text
    except (
        FileNotDecryptedError,
        OSError,
        PdfReadError,
        PdfStreamError,
        TypeError,
        ValueError,
    ) as e:
        return f"(Could not read this PDF: {e})"


def _extract_docx(source) -> str:
    try:
        import docx
        from docx.opc.exceptions import PackageNotFoundError
    except ImportError:
        return "(Word reading requires python-docx - run: pip install python-docx)"

    try:
        document = docx.Document(source)
        return "\n".join(p.text for p in document.paragraphs)
    except (OSError, PackageNotFoundError, TypeError, ValueError) as e:
        return f"(Could not read this Word document: {e})"


def _extract_image(source) -> str:
    try:
        import pytesseract
        from PIL import Image, UnidentifiedImageError
        from pytesseract import TesseractError, TesseractNotFoundError
    except ImportError:
        return (
            "(Image received. Text extraction from images needs "
            "pytesseract + Pillow, and the Tesseract OCR engine "
            "installed on this machine. Install with: "
            "pip install pytesseract pillow, then install Tesseract "
            "itself from https://github.com/tesseract-ocr/tesseract.)"
        )

    try:
        with Image.open(source) as image:
            text = pytesseract.image_to_string(image)
        text = text.strip()
        if not text:
            return "(No readable text found in this image via OCR.)"
        return text
    except (
        OSError,
        TesseractError,
        TesseractNotFoundError,
        TypeError,
        UnidentifiedImageError,
        ValueError,
    ) as e:
        return f"(Could not OCR this image: {e})"


def extract_text(path: str) -> str:
    """Best-effort text extraction for any supported upload."""
    if not os.path.isfile(path):
        return "(File not found.)"

    ext = os.path.splitext(path)[1].lower()

    if ext in TEXT_EXTENSIONS:
        raw = _extract_txt(path)
    elif ext in PDF_EXTENSIONS:
        raw = _extract_pdf(path)
    elif ext in DOCX_EXTENSIONS:
        raw = _extract_docx(path)
    elif ext in IMAGE_EXTENSIONS:
        raw = _extract_image(path)
    else:
        raw = f"(Unsupported file type '{ext}'. Supported: text, PDF, DOCX, and common image formats.)"

    return _truncate(raw)


def extract_text_bytes(filename: str, content: bytes) -> str:
    """Extract upload text directly from memory without writing a local copy."""
    ext = os.path.splitext(filename)[1].lower()
    if ext in TEXT_EXTENSIONS:
        raw = content.decode("utf-8", errors="replace")
    elif ext in PDF_EXTENSIONS:
        raw = _extract_pdf(BytesIO(content))
    elif ext in DOCX_EXTENSIONS:
        raw = _extract_docx(BytesIO(content))
    elif ext in IMAGE_EXTENSIONS:
        raw = _extract_image(BytesIO(content))
    else:
        raw = (
            f"(Unsupported file type '{ext}'. Supported: text, PDF, DOCX, "
            "and common image formats.)"
        )
    return _truncate(raw)


def build_attachment_context(filename: str, extracted_text: str) -> str:
    """The block that gets prepended to the user's next message so the
    LLM sees what was uploaded."""
    return f"[Attached file: {filename}]\n{extracted_text}"
