"""PDF text extraction for web-forager.

The only third-party dependency here is ``pypdf`` (BSD-3-Clause).  It is an
optional dependency: when it is absent, callers receive a clear
``PdfUnavailable`` error instead of a traceback.
"""

from __future__ import annotations

import io
import re
import time
from typing import Any

PDF_MAGIC = b"%PDF-"
# pypdf has had denial-of-service advisories around page-tree and xref parsing.
# Keep the installed package current (>=6.21.4) and put a hard bound on the
# work this module will do on an untrusted document.
MAX_PAGES = 500
MAX_SECONDS = 20.0
# Text drawn in rendering mode 3 is invisible on the page but still present in
# the content stream.  A page can hide a whole paragraph that way, so the
# extraction reports it.  The scan is best effort and bounded.
MAX_INVISIBLE_CHARS = 200_000

_SHOW_TEXT = re.compile(
    rb"(\((?:\\.|[^\\()])*\)|<[0-9A-Fa-f\s]*>)\s*Tj"
    rb"|\[((?:[^\[\]\\]|\\.)*)\]\s*TJ",
    re.S,
)
_TR_SET = re.compile(rb"(?<![\w.])(\d+)\s+Tr\b")
_STRING = re.compile(rb"\((?:\\.|[^\\()])*\)|<[0-9A-Fa-f\s]*>", re.S)


class PdfError(Exception):
    """Base class for PDF failures."""


class PdfUnavailable(PdfError):
    """pypdf is not installed or could not be imported."""


class PdfExtractionError(PdfError):
    """The file is not a readable PDF."""


def is_pdf(data: bytes) -> bool:
    return bool(data) and data[:5] == PDF_MAGIC


def _meta_value(metadata: Any, key: str) -> str:
    try:
        value = metadata.get(key) if metadata else None
    except Exception:
        return ""
    return str(value).strip() if value else ""


def _decode_literal(token: bytes) -> str:
    """Decode a PDF ``(...)`` string literal (escapes and octal included)."""

    body = token[1:-1]
    out = bytearray()
    index = 0
    simple = {ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("b"): 8, ord("f"): 12}
    while index < len(body):
        byte = body[index]
        if byte != 0x5C:
            out.append(byte)
            index += 1
            continue
        index += 1
        if index >= len(body):
            break
        escaped = body[index]
        if escaped in simple:
            out.append(simple[escaped])
            index += 1
        elif 0x30 <= escaped <= 0x37:
            digits = body[index : index + 3]
            keep = 0
            while keep < len(digits) and 0x30 <= digits[keep] <= 0x37:
                keep += 1
            out.append(int(digits[:keep], 8) & 0xFF)
            index += keep
        elif escaped in (10, 13):
            index += 1
        else:
            out.append(escaped)
            index += 1
    return out.decode("utf-8", "replace")


def _decode_hex(token: bytes) -> str:
    body = re.sub(rb"\s+", b"", token[1:-1])
    if len(body) % 2:
        body += b"0"
    try:
        return bytes.fromhex(body.decode("ascii")).decode("utf-8", "replace")
    except ValueError:
        return ""


def _strings_in(segment: bytes) -> list[str]:
    values: list[str] = []
    for match in _STRING.finditer(segment):
        token = match.group(0)
        values.append(_decode_hex(token) if token.startswith(b"<") else _decode_literal(token))
    return values


def _invisible_text(reader: Any, deadline: float) -> tuple[list[str], dict[str, Any]]:
    """Text drawn with ``3 Tr`` plus how much of the document was checked.

    A boolean cannot tell "every page's content stream was read" from "one
    page was read and the rest timed out".  The coverage object makes the
    difference explicit, so the record can say ``not_checked`` instead of
    implying the whole layer was inspected.
    """

    texts: list[str] = []
    total = 0
    total_pages = len(reader.pages)
    pages_read = 0
    timed_out = False
    char_limit_hit = False
    for page in reader.pages:
        if time.monotonic() > deadline:
            timed_out = True
            break
        try:
            contents = page.get_contents()
            data = contents.get_data() if contents is not None else b""
        except Exception:
            continue
        if not data:
            continue
        pages_read += 1
        modes = [(match.start(), int(match.group(1))) for match in _TR_SET.finditer(data)]
        if not modes:
            continue
        for match in _SHOW_TEXT.finditer(data):
            # PDF starts in fill mode (0).  Text shown before any Tr operator
            # is visible; only an explicit 3 Tr makes a run invisible.
            mode = 0
            for position, value in modes:
                if position < match.start():
                    mode = value
                else:
                    break
            if mode != 3:
                continue
            for item in _strings_in(match.group(1) or match.group(2) or b""):
                if not item.strip():
                    continue
                texts.append(item)
                total += len(item)
                if total >= MAX_INVISIBLE_CHARS:
                    char_limit_hit = True
                    break
            if char_limit_hit:
                break
        if char_limit_hit:
            break
    complete = not timed_out and not char_limit_hit and pages_read == total_pages
    return texts, {
        "checked": complete,
        "pages_total": total_pages,
        "pages_read": pages_read,
        "timed_out": timed_out,
        "char_limit_hit": char_limit_hit,
    }


def extract(data: bytes) -> dict[str, Any]:
    """Extract text and document metadata from PDF bytes."""

    if not is_pdf(data):
        raise PdfExtractionError("the supplied data is not a PDF (missing %PDF- header)")
    try:
        from pypdf import PdfReader  # type: ignore
    except ImportError as exc:
        raise PdfUnavailable(
            "pypdf is not installed; enable PDF support with: pip install pypdf"
        ) from exc
    except Exception as exc:  # pragma: no cover - broken installation
        raise PdfUnavailable(f"pypdf could not be imported ({exc}); reinstall it with: pip install pypdf") from exc

    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:
        raise PdfExtractionError(f"cannot open PDF: {exc}") from exc

    pages: list[str] = []
    empty_pages = 0
    truncated = False
    deadline = time.monotonic() + MAX_SECONDS
    for index, page in enumerate(reader.pages, start=1):
        if index > MAX_PAGES or time.monotonic() > deadline:
            truncated = True
            break
        try:
            text = page.extract_text() or ""
        except Exception as exc:  # a single damaged page should not kill the run
            text = f"[page {index}: extraction failed: {exc}]"
        text = text.strip()
        if not text:
            empty_pages += 1
        pages.append(text)

    metadata = reader.metadata
    warnings: list[str] = []
    if truncated:
        warnings.append(
            f"PDF extraction stopped at {len(pages)} page(s) "
            f"(limit: {MAX_PAGES} pages / {MAX_SECONDS:g} s)"
        )
    invisible_texts, invisible_coverage = _invisible_text(reader, deadline)
    invisible = "\n".join(invisible_texts)[:MAX_INVISIBLE_CHARS].strip()
    if invisible:
        warnings.append(
            "PDF draws text with an invisible render mode (3 Tr); that text is "
            "reported separately with provenance invisible_text"
        )
    return {
        "pages": pages,
        "page_count": len(pages),
        "empty_pages": empty_pages,
        "truncated": truncated,
        "warnings": warnings,
        "text": "\n\n".join(pages).strip(),
        "invisible_text": invisible,
        "provenance": "invisible_text" if invisible else "",
        "invisible_checked": bool(invisible_coverage["checked"]),
        "invisible_coverage": invisible_coverage,
        "metadata": {
            "title": _meta_value(metadata, "/Title"),
            "author": _meta_value(metadata, "/Author"),
            "subject": _meta_value(metadata, "/Subject"),
            "creator": _meta_value(metadata, "/Creator"),
            "producer": _meta_value(metadata, "/Producer"),
            "creation_date": _meta_value(metadata, "/CreationDate"),
        },
    }


def to_markdown(document: dict[str, Any], url: str = "") -> str:
    metadata = document.get("metadata") or {}
    title = metadata.get("title") or (url.rsplit("/", 1)[-1] if url else "PDF document")
    lines = [f"# {title}", ""]
    info = " ｜ ".join(
        part
        for part in (
            f"作者：{metadata.get('author')}" if metadata.get("author") else "",
            f"页数：{document.get('page_count')}" if document.get("page_count") else "",
            f"来源：{url}" if url else "",
        )
        if part
    )
    if info:
        lines.extend([f"> {info}", ""])
    for warning in document.get("warnings") or []:
        lines.extend([f"> 警告：{warning}", ""])
    pages = document.get("pages") or []
    for index, text in enumerate(pages, start=1):
        if not text:
            continue
        if len(pages) > 1:
            lines.extend([f"## 第 {index} 页", ""])
        lines.extend([text, ""])
    return "\n".join(lines).strip()


def to_metadata(document: dict[str, Any], url: str = "") -> dict[str, Any]:
    """Return PDF metadata in the same shape as article metadata."""

    source = document.get("metadata") or {}
    return {
        "title": source.get("title", ""),
        "authors": [source["author"]] if source.get("author") else [],
        "published": source.get("creation_date", ""),
        "modified": "",
        "journal": "",
        "volume": "",
        "issue": "",
        "first_page": "",
        "last_page": "",
        "doi": "",
        "arxiv_id": "",
        "abstract": source.get("subject", ""),
        "keywords": [],
        "language": "",
        "site_name": "PDF",
        "canonical_url": url,
        "og_type": "pdf",
    }
