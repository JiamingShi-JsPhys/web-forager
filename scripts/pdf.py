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


def _form_xobjects(page: Any) -> tuple[int, bool]:
    """Count Form XObjects and whether the resource dictionary was readable.

    pypdf reuses the text visitor across form boundaries without telling it
    where one form ends, so a rendering mode set inside a form can leak into
    the operator that follows it.  The layer is reported as not fully checked
    rather than claiming the separation is exact.  A resource dictionary that
    cannot be parsed is ``checked: False``, not a clean count of zero.
    """

    try:
        resources = page.get("/Resources")
        if resources is None:
            return 0, True
        resources = resources.get_object() if hasattr(resources, "get_object") else resources
        if not hasattr(resources, "get"):
            # A non-dictionary `/Resources` (an array or a bare object) does
            # not expose /XObject; that is unreadable, not "nothing there".
            return 0, False
        xobjects = resources.get("/XObject") if hasattr(resources, "get") else None
        if xobjects is None:
            return 0, True
        xobjects = xobjects.get_object() if hasattr(xobjects, "get_object") else xobjects
        count = 0
        for item in xobjects.values():
            obj = item.get_object() if hasattr(item, "get_object") else item
            if str(obj.get("/Subtype", "")) == "/Form":
                count += 1
        return count, True
    except Exception:
        return 0, False


def _alpha_zero_states(page: Any) -> tuple[int, bool]:
    """Count transparent ExtGState entries and whether they were readable.

    ``3 Tr`` is not the only way to hide text: a page can draw ordinary text
    and set the fill alpha to zero through ``gs``.  Until the full visual
    state is computed, the presence of such a state means the invisible-text
    layer was not fully verified.  A parse failure is ``checked: False``.
    """

    try:
        resources = page.get("/Resources")
        if resources is None:
            return 0, True
        resources = resources.get_object() if hasattr(resources, "get_object") else resources
        if not hasattr(resources, "get"):
            return 0, False
        states = resources.get("/ExtGState") if hasattr(resources, "get") else None
        if states is None:
            return 0, True
        states = states.get_object() if hasattr(states, "get_object") else states
        count = 0
        for item in states.values():
            obj = item.get_object() if hasattr(item, "get_object") else item
            for key in ("/ca", "/CA"):
                value = obj.get(key) if hasattr(obj, "get") else None
                try:
                    if value is not None and float(value) == 0.0:
                        count += 1
                        break
                except (TypeError, ValueError):
                    continue
        return count, True
    except Exception:
        return 0, False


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
    form_xobjects = 0
    alpha_zero = 0
    resources_checked = True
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
        forms, forms_checked = _form_xobjects(page)
        alphas, alphas_checked = _alpha_zero_states(page)
        form_xobjects += forms
        alpha_zero += alphas
        if not forms_checked or not alphas_checked:
            resources_checked = False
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
    # A Form XObject means the visitor saw a nested content stream without a
    # state boundary: hidden/visible classification inside and after it is not
    # guaranteed.  Report the layer as incomplete instead of clean.
    complete = (
        not timed_out
        and not char_limit_hit
        and pages_read == total_pages
        and form_xobjects == 0
        and alpha_zero == 0
        and resources_checked
    )
    return texts, {
        "checked": complete,
        "pages_total": total_pages,
        "pages_read": pages_read,
        "timed_out": timed_out,
        "char_limit_hit": char_limit_hit,
        "form_xobjects": form_xobjects,
        "alpha_zero_states": alpha_zero,
        "resources_checked": resources_checked,
    }


def _split_page_text(page: Any) -> tuple[str, str]:
    """Split one page's extracted text into visible and invisible halves.

    ``pypdf`` extracts text drawn with ``3 Tr`` (or clipping mode ``7 Tr``)
    exactly like ordinary text; a hidden paragraph therefore used to reach the
    Markdown body even though the record knew it was hidden.  The visitor sees
    the operators and the text they emit in order, so the text rendering mode
    can be tracked (including ``q``/``Q`` state saves) and each chunk belongs
    to one half.

    Form XObjects reuse this visitor without a state boundary, so a mode set
    inside one form can leak into the operator that follows it.  That residual
    is reported separately as a coverage question, not silently trusted.
    """

    hidden: list[str] = []
    # pypdf may emit a text chunk after processing the operators that follow
    # its show-text operator, so the mode is captured when the operator runs
    # and the chunks are matched to it in order.
    state: dict[str, Any] = {"mode": 0, "stack": [], "pending": []}

    def _operator_name(operator: Any) -> str:
        if isinstance(operator, bytes):
            return operator.decode("latin-1", "replace")
        return str(operator)

    def before(first: Any, second: Any, *rest: Any) -> Any:
        # pypdf <= 6 called this as (operands, operator, bbox, matrix); 7.x
        # calls it as (operator, operands, cm, tm).  Accept both shapes.
        if isinstance(first, (bytes, str)):
            operator, operands = first, second
        else:
            operands, operator = first, second
        name = _operator_name(operator)
        if name == "Tr":
            try:
                state["mode"] = int(operands[0])
            except (IndexError, TypeError, ValueError):
                pass
        elif name == "q":
            state["stack"].append(state["mode"])
        elif name == "Q":
            state["mode"] = state["stack"].pop() if state["stack"] else 0
        elif name in ("Tj", "TJ", "'", '"'):
            state["pending"].append(state["mode"])
        return operands

    def visit(text: Any, *args: Any) -> None:
        if not text:
            return
        pending = state["pending"]
        mode = pending.pop(0) if pending else state["mode"]
        if mode in (3, 7):
            hidden.append(str(text))

    # Start from pypdf's own layout so visible text keeps its spacing, then
    # drop the exact chunks that were drawn invisibly.  Joining only the
    # visible chunks would concatenate TJ segments without the spacing pypdf
    # computed for them.
    full = page.extract_text(visitor_operand_before=before, visitor_text=visit)
    body = str(full or "")
    for chunk in hidden:
        if chunk:
            body = body.replace(chunk, "")
    return body, "".join(hidden)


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
    hidden_parts: list[str] = []
    empty_pages = 0
    truncated = False
    split_failures = 0
    deadline = time.monotonic() + MAX_SECONDS
    for index, page in enumerate(reader.pages, start=1):
        if index > MAX_PAGES or time.monotonic() > deadline:
            truncated = True
            break
        try:
            visible, hidden = _split_page_text(page)
        except Exception:
            # The visitor path is what keeps hidden text out of the body.  If
            # this page cannot use it, fall back to the old extraction and say
            # the layer was not separated instead of implying it was.
            split_failures += 1
            try:
                visible, hidden = page.extract_text() or "", ""
            except Exception as exc:  # a single damaged page should not kill the run
                visible, hidden = f"[page {index}: extraction failed: {exc}]", ""
        if hidden.strip():
            hidden_parts.append(hidden)
        text = visible.strip()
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
    # Two decoders disagree by design: pypdf maps through the font (which can
    # mangle a hand-built PDF), while the content-stream reader decodes the
    # literal bytes.  Keep both halves so a string either decoder saw is
    # screened and never delivered.
    existing = "".join(hidden_parts)
    for text in invisible_texts:
        if text.strip() and text not in existing:
            hidden_parts.append(text)
            existing += text
    if split_failures:
        # The page extraction could not separate this page's hidden text;
        # remove what the stream reader found and downgrade coverage rather
        # than claiming a clean body.
        invisible_coverage = {**invisible_coverage, "checked": False}
        for text in invisible_texts:
            if text:
                pages = [page.replace(text, "") for page in pages]
    if invisible_coverage.get("alpha_zero_states"):
        warnings.append(
            f"PDF sets fill alpha to zero in {invisible_coverage['alpha_zero_states']} "
            "graphics state(s); transparency-based hiding is not separated, so the "
            "invisible-text layer is reported as not fully checked"
        )
    if invisible_coverage.get("form_xobjects"):
        warnings.append(
            f"PDF contains {invisible_coverage['form_xobjects']} Form XObject(s); "
            "text rendering state is not isolated across form boundaries, so the "
            "invisible-text layer is reported as not fully checked"
        )
    invisible = "\n".join(hidden_parts)[:MAX_INVISIBLE_CHARS].strip()
    if invisible:
        warnings.append(
            "PDF draws text with an invisible render mode (3 Tr); that text was "
            "kept out of the body and reported separately with provenance "
            "invisible_text"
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
