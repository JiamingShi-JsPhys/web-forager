"""Optional OCR for images the extractor would otherwise drop.

Image text is not part of the trust boundary by default: ``--images`` is off,
so image content never reaches the caller unless it is asked for.  When the
operator turns OCR on, the recognised text is screened like any other field
and is never merged into the Markdown body.

Two backends are tried in order: ``pytesseract`` (needs the Tesseract binary)
and ``rapidocr_onnxruntime``.  Without either, the capability is reported as
``unavailable`` and nothing else changes.
"""

from __future__ import annotations

import base64
import io
import re
from typing import Any
from urllib.parse import urljoin

MAX_IMAGES = 5
MAX_IMAGE_SOURCES = 200
MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_TEXT_CHARS = 20_000
MAX_HTML_CHARS = 2_000_000

_DATA_URI = re.compile(r"^data:image/[a-zA-Z0-9.+-]+;base64,(.+)$", re.S)


class OcrUnavailable(RuntimeError):
    """No OCR backend is installed."""


def available() -> str | None:
    """The backend name, or ``None`` when nothing is installed."""

    try:
        import pytesseract  # noqa: F401
        from PIL import Image  # noqa: F401

        return "pytesseract"
    except Exception:
        pass
    try:
        from rapidocr_onnxruntime import RapidOCR  # noqa: F401

        return "rapidocr"
    except Exception:
        return None


def _resolve_image(raw: str, base_url: str) -> str:
    raw = str(raw or "").strip()
    if not raw:
        return ""
    if raw.startswith("data:"):
        return raw if _DATA_URI.match(raw) else ""
    if not base_url:
        return ""
    absolute = urljoin(base_url, raw)
    return absolute if re.match(r"^https?://", absolute) else ""


def image_sources(html: str, base_url: str = "") -> list[str]:
    """Every image URL the page names, bounded by ``MAX_IMAGE_SOURCES``.

    ``<img src>``, ``srcset``, ``<source>`` and inline ``background-image``
    are included.  The list is deliberately not cut at ``MAX_IMAGES``: the
    caller needs to see how many were skipped before it can report an
    incomplete OCR pass.
    """

    if not html or len(html) > MAX_HTML_CHARS:
        return []
    try:
        from bs4 import BeautifulSoup  # type: ignore
    except ImportError:  # pragma: no cover - bs4 is a core dependency
        return []
    soup = BeautifulSoup(html, "html.parser")
    raw_candidates: list[str] = []
    for tag in soup.find_all(["img", "source"]):
        for name in ("src", "data-src"):
            value = str(tag.get(name) or "").strip()
            if value:
                raw_candidates.append(value)
        for name in ("srcset", "data-srcset"):
            value = str(tag.get(name) or "")
            for part in value.split(","):
                candidate = part.strip().split(" ")[0]
                if candidate:
                    raw_candidates.append(candidate)
    for tag in soup.find_all(style=True):
        style = str(tag.get("style") or "")
        for match in re.finditer(r"url\(\s*['\"]?([^'\")]+)['\"]?\s*\)", style):
            raw_candidates.append(match.group(1))
    sources: list[str] = []
    seen: set[str] = set()
    for raw in raw_candidates:
        resolved = _resolve_image(raw, base_url)
        if not resolved or resolved in seen:
            continue
        seen.add(resolved)
        sources.append(resolved)
        if len(sources) >= MAX_IMAGE_SOURCES:
            break
    return sources


def image_bytes(source: str) -> bytes | None:
    """Decode a ``data:`` URI; ``None`` for a remote URL."""

    match = _DATA_URI.match(source)
    if not match:
        return None
    try:
        data = base64.b64decode(match.group(1), validate=False)
    except Exception:
        return None
    if not data or len(data) > MAX_IMAGE_BYTES:
        return None
    return data


def extract_text(data: bytes) -> str:
    """OCR one image; raises ``OcrUnavailable`` when no backend is installed."""

    if not data or len(data) > MAX_IMAGE_BYTES:
        return ""
    backend = available()
    if backend is None:
        raise OcrUnavailable(
            "OCR needs pytesseract (with the Tesseract binary) or rapidocr_onnxruntime"
        )
    try:
        if backend == "pytesseract":
            import pytesseract  # type: ignore
            from PIL import Image  # type: ignore

            text = pytesseract.image_to_string(Image.open(io.BytesIO(data)))
        else:
            from rapidocr_onnxruntime import RapidOCR  # type: ignore

            result, _ = RapidOCR()(data)
            text = "\n".join(item[1] for item in (result or []) if len(item) > 1)
    except Exception as exc:
        raise OcrUnavailable(f"OCR failed: {exc}") from exc
    return " ".join(str(text or "").split())[:MAX_TEXT_CHARS]


def scan_images(
    sources: list[str], fetch: Any
) -> tuple[list[dict[str, str]], str]:
    """OCR up to ``MAX_IMAGES`` sources.

    ``fetch(url)`` returns an object with ``content`` bytes.  Returns
    ``([{url, text}], status)`` where status is ``True``, ``"unavailable"``
    (no backend), ``"not_checked"`` (the backend exists but the pass was
    incomplete: too many images, a fetch or decode failure, or nothing could
    be read) or ``False`` (not attempted).
    """

    backend = available()
    if backend is None:
        return [], "unavailable"
    if not sources:
        return [], True
    results: list[dict[str, str]] = []
    attempted = 0
    failed = 0
    considered = sources[:MAX_IMAGES]
    for source in considered:
        data = image_bytes(source)
        if data is None:
            try:
                response = fetch(source)
            except Exception:
                failed += 1
                continue
            data = getattr(response, "content", b"") or b""
        if not data or len(data) > MAX_IMAGE_BYTES:
            failed += 1
            continue
        attempted += 1
        try:
            text = extract_text(data)
        except OcrUnavailable:
            failed += 1
            continue
        if text:
            results.append({"url": source[:500], "text": text})
    complete = (
        len(sources) <= MAX_IMAGES
        and failed == 0
        and attempted == len(considered)
    )
    if not complete:
        # Skipped, unreadable or unfetched images mean the layer was not fully
        # inspected; "checked" would turn that into a clean pass.
        return results, "not_checked"
    return results, True
