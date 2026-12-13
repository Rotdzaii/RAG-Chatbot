"""Page-local OCR fallback. Images and recognized text never go to disk."""

from contextlib import closing
from io import BytesIO
import logging
import math
import os
from pathlib import Path
import subprocess
from threading import Lock
from time import monotonic

from rag.pdf_memory import log_pdf_memory


logger = logging.getLogger("uvicorn.error")

# PDFium is not thread-safe; FastAPI runs sync uploads in worker threads.
_PDFIUM_LOCK = Lock()


class OCRUnavailable(RuntimeError):
    """The renderer, Tesseract executable or required language data is missing."""


class OCRFailed(RuntimeError):
    """Rendering or recognition failed; do not ingest a partial document."""


class OCRNoText(ValueError):
    """A nonwhite page could not be recognized."""


def _run(command: list[str], timeout: float, content: bytes | None = None) -> bytes:
    try:
        result = subprocess.run(
            command, input=content, capture_output=True, timeout=timeout,
            env={"OMP_THREAD_LIMIT": "1", **os.environ},
            check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError as error:
        raise OCRUnavailable("PDF OCR requires Tesseract with vie and eng language data") from error
    except subprocess.TimeoutExpired as error:
        raise OCRFailed("PDF OCR timed out") from error
    except OSError as error:
        raise OCRFailed("PDF OCR engine could not be started") from error
    if result.returncode:
        raise OCRFailed("PDF OCR engine failed")
    return result.stdout


# A4 at 300 DPI is about 8.7 million pixels. Larger pages are downscaled.
_MAX_PIXELS = 9_000_000


# Exclude logos on otherwise native pages. Compute in PDF points, never
# decode image objects just to decide whether the page needs recognition.
_MIN_IMAGE_SHARE = 0.25


def _image_crop(page, mixed: bool) -> tuple[float, float, float, float] | None:
    """Use a crop only for a single large, unrotated image. None skips OCR."""
    from pypdfium2 import raw

    full = (0., 0., 0., 0.)
    left, bottom, right, top = page.get_bbox()
    area = (right - left) * (top - bottom)
    crop = None
    images = 0
    other_graphics = False
    for obj in page.get_objects():
        if obj.type != raw.FPDF_PAGEOBJ_IMAGE:
            if obj.type != raw.FPDF_PAGEOBJ_TEXT:
                other_graphics = True
            continue
        images += 1
        x0, y0, x1, y1 = obj.get_bounds()
        width = max(0., min(x1, right) - max(x0, left))
        height = max(0., min(y1, top) - max(y0, bottom))
        if width * height >= area * _MIN_IMAGE_SHARE:
            # Keep a small white margin for Tesseract.
            crop = tuple(max(0., gap - 4) for gap in
                         (x0 - left, y0 - bottom, right - x1, top - y1))
    if mixed and crop is None:
        return None
    if images != 1 or other_graphics or page.get_rotation():
        return full
    return crop or full


def _render_page(pdf, index: int, mixed: bool = False) -> tuple[bytes, int] | None:
    # Drop the page, bitmap and Pillow view before launching Tesseract or
    # rendering another page. A grayscale bitmap uses one byte per pixel.
    with closing(pdf[index]) as page:
        crop = _image_crop(page, mixed)
        if crop is None:
            return None
        width, height = page.get_size()
        scale = min(300 / 72, math.sqrt(_MAX_PIXELS / (width * height)))
        with closing(page.render(scale=scale, crop=crop, grayscale=True)) as bitmap:
            with bitmap.to_pil() as image:
                if image.getextrema() == (255, 255):
                    return None
                with BytesIO() as buffer:
                    image.save(buffer, format="PNG")
                    return buffer.getvalue(), max(1, round(scale * 72))


def _merge_native(native: str, recognized: str) -> str:
    """Keep native headings verbatim and do not repeat them in OCR results."""
    if not native:
        return recognized
    known = {" ".join(line.casefold().split()) for line in native.splitlines()}
    extra = [line for line in recognized.splitlines()
             if line.strip() and " ".join(line.casefold().split()) not in known]
    return "\n".join([native, *extra])


def ocr_empty_pages(path: Path, page_texts: list[str], mixed: set[int]) -> list[str]:
    """Retain native text and page order; inspect sparse mixed pages too.

    Preserve native text when a mixed page has no additional recognized words.
    A nonwhite page without any native or recognized text rejects the document.
    """
    try:
        import pypdfium2 as pdfium
        from PIL import Image  # noqa: F401 - required by the PDFium PIL adapter
    except (ImportError, OSError) as error:
        raise OCRUnavailable("PDF OCR requires pypdfium2 and Pillow; sync backend dependencies") from error

    result = list(page_texts)
    ready = False
    try:
        with _PDFIUM_LOCK, pdfium.PdfDocument(path) as pdf:
            if len(pdf) != len(page_texts):
                raise OCRFailed("PDF OCR page count mismatch")
            for index, text in enumerate(page_texts):
                if text.strip() and index not in mixed:
                    continue
                rendered = _render_page(pdf, index, index in mixed)
                if rendered is None:
                    continue
                if not ready:
                    from config import settings

                    log_pdf_memory("ocr")

                    command = getattr(settings, "rag_tesseract_cmd", "tesseract")
                    timeout = getattr(settings, "rag_ocr_timeout_seconds", 180)
                    if timeout <= 0:
                        raise OCRUnavailable("PDF OCR timeout must be positive")
                    try:
                        languages = _run([command, "--list-langs"], min(timeout, 15)).decode("utf-8").splitlines()
                        if not {"vie", "eng"}.issubset({line.strip() for line in languages}):
                            raise OCRUnavailable("PDF OCR requires both vie and eng Tesseract language data")
                    except (OCRFailed, OCRUnavailable) as error:
                        logger.warning("[RAG] pdf stage=ocr_failed page=%d step=languages reason=%s",
                                       index + 1, error)
                        raise
                    ready = True
                start = monotonic()
                try:
                    output = _run(
                        [command, "stdin", "stdout", "-l", "vie+eng", "--dpi", str(rendered[1])],
                        timeout, rendered[0],
                    )
                except (OCRFailed, OCRUnavailable) as error:
                    logger.warning("[RAG] pdf stage=ocr_failed page=%d elapsed=%.2fs reason=%s",
                                   index + 1, monotonic() - start, error)
                    raise
                finally:
                    del rendered
                result[index] = _merge_native(text, output.decode("utf-8").strip())
                if not result[index]:
                    logger.warning("[RAG] pdf stage=ocr_failed page=%d reason=no_text", index + 1)
                    raise OCRNoText(f"No text recognized by OCR on PDF page {index + 1}")
                logger.info("[RAG] pdf stage=ocr_done page=%d elapsed=%.2fs mixed=%s added_chars=%d",
                            index + 1, monotonic() - start, index in mixed, len(result[index]) - len(text))
    except (OCRUnavailable, OCRFailed, OCRNoText):
        raise
    except Exception as error:
        raise OCRFailed("PDF OCR rendering or decoding failed") from error
    return result
