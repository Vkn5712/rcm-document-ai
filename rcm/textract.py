"""Get the text of a PDF: its own text layer when it has one, Tesseract OCR when it is a scan.

Layout mode keeps each printed row on one line with its columns spaced out, which is what the
rule extractor needs. Tesseract with page segmentation mode 6 (one uniform block of text) does
the same for scans.
"""

from __future__ import annotations

import io
import time
from dataclasses import dataclass
from typing import Literal

MIN_TEXT_CHARS = 40  # fewer characters than this in the text layer means it is a scan
OCR_DPI = 300


@dataclass
class PageText:
    text: str
    source: Literal["text_layer", "ocr"]
    seconds: float
    ocr_confidence: float | None = None  # mean Tesseract word confidence, 0-100


def pdf_text(pdf: bytes) -> PageText:
    from pypdf import PdfReader

    started = time.perf_counter()
    reader = PdfReader(io.BytesIO(pdf))
    text = "\n".join(p.extract_text(extraction_mode="layout") or "" for p in reader.pages)
    if len(text.strip()) >= MIN_TEXT_CHARS:
        return PageText(_tidy(text), "text_layer", time.perf_counter() - started)
    return ocr(pdf, started)


def ocr(pdf: bytes, started: float | None = None) -> PageText:
    import pypdfium2 as pdfium
    import pytesseract

    started = started or time.perf_counter()
    texts, confs = [], []
    for page in pdfium.PdfDocument(pdf):
        img = page.render(scale=OCR_DPI / 72).to_pil().convert("L")
        texts.append(pytesseract.image_to_string(img, config="--psm 6"))
        data = pytesseract.image_to_data(img, config="--psm 6", output_type=pytesseract.Output.DICT)
        confs += [float(c) for c, w in zip(data["conf"], data["text"]) if w.strip() and float(c) >= 0]
    mean = sum(confs) / len(confs) if confs else 0.0
    return PageText(_tidy("\n".join(texts)), "ocr", time.perf_counter() - started, round(mean, 1))


def _tidy(text: str) -> str:
    return "\n".join(line.rstrip() for line in text.splitlines() if line.strip())
