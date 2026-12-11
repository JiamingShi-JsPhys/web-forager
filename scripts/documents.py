"""Office-document and ebook extraction without extra dependencies.

DOCX, XLSX and EPUB are ZIP containers with XML inside, so the standard
library is enough.  XML is parsed through :func:`engine.parse_xml` (defused
when available, DOCTYPE/ENTITY rejected otherwise), and archive expansion is
capped to avoid zip bombs.
"""

from __future__ import annotations

import csv
import io
import posixpath
import re
import zipfile
from typing import Any

from . import engine

ZIP_MAGIC = b"PK\x03\x04"
_MAX_ENTRIES = 5_000
_MAX_UNCOMPRESSED = 64 * 1024 * 1024
_MAX_ENTRY = 24 * 1024 * 1024

_CSS_IMPORT = re.compile(
    r"@import\s+(?:url\(\s*)?['\"]?([^'\")\s;]+)", re.I
)
_EPUB_CSS_MAX_DEPTH = 3
_EPUB_CSS_MAX_FILES = 16

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_DC = "{http://purl.org/dc/elements/1.1/}"
_CONTAINER = "{urn:oasis:names:tc:opendocument:xmlns:container}"
_OPF = "{http://www.idpf.org/2007/opf}"

CONTENT_TYPES = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/epub+zip": "epub",
    "text/csv": "csv",
    "application/csv": "csv",
}


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _open_zip(data: bytes) -> zipfile.ZipFile:
    archive = zipfile.ZipFile(io.BytesIO(data))
    infos = archive.infolist()
    if len(infos) > _MAX_ENTRIES:
        raise engine.ExtractionError("archive contains too many entries")
    if sum(info.file_size for info in infos) > _MAX_UNCOMPRESSED:
        raise engine.ExtractionError("archive expands beyond the safety limit")
    return archive


def _read_member(archive: zipfile.ZipFile, name: str) -> bytes:
    info = archive.getinfo(name)
    if info.file_size > _MAX_ENTRY:
        raise engine.ExtractionError(f"archive member too large: {name}")
    return archive.read(name)


def detect(data: bytes, content_type: str = "", url: str = "") -> str:
    """Return docx/xlsx/epub/csv, or '' when the payload is not one of them."""

    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    if ctype in CONTENT_TYPES:
        return CONTENT_TYPES[ctype]
    lowered = (url or "").lower().split("?", 1)[0]
    if lowered.endswith(".csv"):
        return "csv"
    if data[:4] != ZIP_MAGIC:
        return ""
    try:
        with _open_zip(data) as archive:
            names = set(archive.namelist())
            if "word/document.xml" in names:
                return "docx"
            if "xl/workbook.xml" in names:
                return "xlsx"
            if "META-INF/container.xml" in names:
                return "epub"
    except (zipfile.BadZipFile, engine.ExtractionError, KeyError):
        return ""
    return ""


# ---------------------------------------------------------------------------
# DOCX
# ---------------------------------------------------------------------------


def _vanish_value(node: Any) -> bool:
    """``w:vanish`` is true unless it is explicitly switched off."""

    if node is None:
        return False
    value = str(node.get(f"{_W}val", "") or "").lower()
    return value not in ("0", "false", "off")


class _DocxStyles:
    """Resolve ``w:vanish`` through the style hierarchy.

    Word hides text in more than one place.  The direct ``w:rPr/w:vanish`` is
    the obvious one, but the same property can come from a character style
    (``w:rStyle``), the paragraph style's run properties, or
    ``docDefaults``.  Checking only the run would deliver text a reader never
    sees.  Nearest definition wins, following ``w:basedOn`` with a cycle
    guard.
    """

    def __init__(self, root: Any | None):
        self._vanish: dict[str, bool] = {}
        self._based_on: dict[str, str] = {}
        self.default_hidden = False
        if root is None:
            return
        self.default_hidden = _vanish_value(
            root.find(f"{_W}docDefaults/{_W}rPrDefault/{_W}rPr/{_W}vanish")
        )
        for style in root.findall(f"{_W}style"):
            style_id = str(style.get(f"{_W}styleId", "") or "")
            if not style_id:
                continue
            based = style.find(f"{_W}basedOn")
            if based is not None:
                self._based_on[style_id] = str(based.get(f"{_W}val", "") or "")
            vanish = style.find(f"{_W}rPr/{_W}vanish")
            if vanish is not None:
                self._vanish[style_id] = _vanish_value(vanish)

    def _resolved(self, style_id: str) -> bool | None:
        seen: set[str] = set()
        current = style_id
        while current and current not in seen:
            seen.add(current)
            if current in self._vanish:
                return self._vanish[current]
            current = self._based_on.get(current, "")
        return None

    def run_hidden(self, run: Any, paragraph: Any | None) -> bool:
        direct = run.find(f"{_W}rPr/{_W}vanish")
        if direct is not None:
            return _vanish_value(direct)
        rstyle = run.find(f"{_W}rPr/{_W}rStyle")
        if rstyle is not None:
            resolved = self._resolved(str(rstyle.get(f"{_W}val", "") or ""))
            if resolved is not None:
                return resolved
        if paragraph is not None:
            pstyle = paragraph.find(f"{_W}pPr/{_W}pStyle")
            if pstyle is not None:
                resolved = self._resolved(str(pstyle.get(f"{_W}val", "") or ""))
                if resolved is not None:
                    return resolved
        return self.default_hidden


def _docx_run_hidden(
    run: Any, styles: _DocxStyles | None = None, paragraph: Any | None = None
) -> bool:
    """True when a run is hidden, directly or through an inherited style."""

    if styles is not None:
        return styles.run_hidden(run, paragraph)
    vanish = run.find(f"{_W}rPr/{_W}vanish")
    if vanish is None:
        return False
    return _vanish_value(vanish)


def _docx_run_texts(
    node: Any, styles: _DocxStyles | None = None
) -> tuple[str, str]:
    """Split a paragraph into what a reader sees and what only a parser sees.

    ``w:vanish`` is a run property, not a paragraph one, so one paragraph can
    mix visible and hidden runs.  The hidden half goes to the hidden-text field
    only: delivering it in the Markdown body would put the vanished
    instruction back in front of the caller.
    """

    visible: list[str] = []
    hidden: list[str] = []
    for run in node.iter(f"{_W}r"):
        target = hidden if _docx_run_hidden(run, styles, node) else visible
        for child in run:
            if child.tag == f"{_W}t":
                target.append(child.text or "")
            elif child.tag == f"{_W}tab":
                target.append("\t")
            elif child.tag == f"{_W}br":
                target.append("\n")
    return "".join(visible).strip(), "".join(hidden).strip()


def _docx_paragraph(node: Any, styles: _DocxStyles | None = None) -> str:
    """Visible text of a paragraph; hidden runs are returned separately."""

    return _docx_run_texts(node, styles)[0]


def _docx_style(node: Any) -> str:
    style = node.find(f"{_W}pPr/{_W}pStyle")
    if style is not None:
        return style.get(f"{_W}val", "") or ""
    return ""


def _docx_table(
    node: Any, styles: _DocxStyles | None = None
) -> tuple[dict[str, Any], list[str]]:
    rows: list[list[str]] = []
    hidden_parts: list[str] = []
    for row in node.findall(f"{_W}tr"):
        cells = []
        for cell in row.findall(f"{_W}tc"):
            visible_parts: list[str] = []
            for paragraph in cell.findall(f"{_W}p"):
                visible, hidden = _docx_run_texts(paragraph, styles)
                if visible:
                    visible_parts.append(visible)
                if hidden:
                    hidden_parts.append(hidden)
            cells.append(" ".join(visible_parts))
        if cells:
            rows.append(cells)
    table = {
        "caption": "",
        "headers": rows[0] if rows else [],
        "rows": rows[1:] if rows else [],
    }
    return table, hidden_parts


def _table_markdown(table: dict[str, Any]) -> str:
    headers = [str(value) for value in table.get("headers") or []]
    rows = [[str(value) for value in row] for row in table.get("rows") or []]
    width = max([len(headers)] + [len(row) for row in rows]) if headers or rows else 0
    if not width:
        return ""
    headers += [""] * (width - len(headers))
    lines = ["| " + " | ".join(headers) + " |", "| " + " | ".join(["---"] * width) + " |"]
    for row in rows:
        row += [""] * (width - len(row))
        lines.append("| " + " | ".join(cell.replace("|", "\\|") for cell in row) + " |")
    return "\n".join(lines)


def extract_docx(data: bytes) -> dict[str, Any]:
    with _open_zip(data) as archive:
        names = set(archive.namelist())
        document = engine.parse_xml(_read_member(archive, "word/document.xml").decode("utf-8", "replace"))
        styles = _DocxStyles(None)
        styles_checked = True
        if "word/styles.xml" in names:
            try:
                styles = _DocxStyles(
                    engine.parse_xml(
                        _read_member(archive, "word/styles.xml").decode("utf-8", "replace")
                    )
                )
            except Exception:
                # The file exists but cannot be read: a hidden style may be in
                # it, so the inherited-style layer is not "checked".  Keep the
                # direct-run check and report the layer as incomplete.
                styles_checked = False
                styles = _DocxStyles(None)
        metadata: dict[str, str] = {}
        if "docProps/core.xml" in names:
            core = engine.parse_xml(_read_member(archive, "docProps/core.xml").decode("utf-8", "replace"))
            metadata = {
                "title": _clean((core.findtext(f"{_DC}title") or "")),
                "creator": _clean((core.findtext(f"{_DC}creator") or "")),
                "subject": _clean((core.findtext(f"{_DC}subject") or "")),
                "created": _clean((core.findtext(f"{_DC}created") or "")),
            }
        # Comments, footnotes, endnotes, headers and footers are not part of
        # the body the extractor returns.  They are read so the screen sees
        # them, and kept beside the Markdown rather than merged into it.
        supplementary: list[dict[str, str]] = []
        for member, kind in (
            ("word/comments.xml", "comment"),
            ("word/footnotes.xml", "footnote"),
            ("word/endnotes.xml", "endnote"),
        ):
            if member not in names:
                continue
            try:
                root = engine.parse_xml(_read_member(archive, member).decode("utf-8", "replace"))
            except Exception:
                continue
            for node in root:
                visible_parts: list[str] = []
                for paragraph in node.findall(f"{_W}p"):
                    visible, hidden = _docx_run_texts(paragraph, styles)
                    if visible:
                        visible_parts.append(visible)
                    if hidden:
                        supplementary.append({"kind": f"{kind}_hidden", "text": hidden})
                text = " ".join(visible_parts).strip()
                if text:
                    supplementary.append({"kind": kind, "text": text})
                    if len(supplementary) >= 50:
                        break
        for member in sorted(names):
            if not member.startswith("word/"):
                continue
            if not (member.startswith("word/header") or member.startswith("word/footer")):
                continue
            if not member.endswith(".xml"):
                continue
            try:
                root = engine.parse_xml(_read_member(archive, member).decode("utf-8", "replace"))
            except Exception:
                continue
            kind = "header" if "header" in member else "footer"
            visible_parts: list[str] = []
            for paragraph in root.iter(f"{_W}p"):
                visible, hidden = _docx_run_texts(paragraph, styles)
                if visible:
                    visible_parts.append(visible)
                if hidden:
                    supplementary.append({"kind": f"{kind}_hidden", "text": hidden})
            text = " ".join(visible_parts).strip()
            if text:
                supplementary.append({"kind": kind, "text": text})
            if len(supplementary) >= 50:
                break

    body = document.find(f"{_W}body")
    blocks: list[str] = []
    tables: list[dict[str, Any]] = []
    hidden_blocks: list[str] = []
    if body is not None:
        for child in body:
            if child.tag == f"{_W}p":
                text, hidden = _docx_run_texts(child, styles)
                if hidden:
                    hidden_blocks.append(hidden)
                if not text:
                    continue
                style = _docx_style(child)
                match = re.search(r"Heading\s*(\d)", style, re.I)
                if match:
                    blocks.append("#" * min(int(match.group(1)), 6) + " " + text)
                elif style.lower() in ("title",):
                    blocks.append("# " + text)
                elif style.lower() in ("subtitle",):
                    blocks.append("## " + text)
                elif child.find(f".//{_W}numPr") is not None:
                    blocks.append("- " + text)
                else:
                    blocks.append(text)
            elif child.tag == f"{_W}tbl":
                table, hidden_parts = _docx_table(child, styles)
                hidden_blocks.extend(hidden_parts)
                if table["headers"] or table["rows"]:
                    tables.append(table)
                    blocks.append(_table_markdown(table))

    markdown = "\n\n".join(blocks).strip()
    if not markdown:
        raise engine.ExtractionError("DOCX contains no readable text")
    title = metadata.get("title") or (blocks[0].lstrip("# ").strip() if blocks else "")
    return {
        "kind": "docx",
        "title": title,
        "markdown": markdown,
        "tables": tables,
        "hidden_text": "\n\n".join(dict.fromkeys(hidden_blocks)),
        "provenance": "hidden_run" if hidden_blocks else "",
        "styles_checked": styles_checked,
        "supplementary": supplementary,
        "metadata": {
            "title": title,
            "authors": [metadata["creator"]] if metadata.get("creator") else [],
            "published": metadata.get("created", ""),
            "abstract": metadata.get("subject", ""),
            "site_name": "DOCX",
        },
    }


# ---------------------------------------------------------------------------
# XLSX
# ---------------------------------------------------------------------------


def _column_index(reference: str) -> int:
    letters = re.match(r"([A-Z]+)", reference.upper())
    if not letters:
        return 0
    index = 0
    for letter in letters.group(1):
        index = index * 26 + (ord(letter) - 64)
    return max(0, index - 1)


def extract_xlsx(data: bytes, max_rows: int = 500, max_columns: int = 40) -> dict[str, Any]:
    with _open_zip(data) as archive:
        names = set(archive.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            root = engine.parse_xml(_read_member(archive, "xl/sharedStrings.xml").decode("utf-8", "replace"))
            for item in root.findall(f"{_S}si"):
                shared.append("".join(node.text or "" for node in item.iter(f"{_S}t")))

        workbook = engine.parse_xml(_read_member(archive, "xl/workbook.xml").decode("utf-8", "replace"))
        rels: dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names:
            rel_root = engine.parse_xml(
                _read_member(archive, "xl/_rels/workbook.xml.rels").decode("utf-8", "replace")
            )
            for rel in rel_root.findall(f"{_PKG_REL}Relationship"):
                rels[rel.get("Id", "")] = rel.get("Target", "")

        sheets: list[dict[str, Any]] = []
        hidden_blocks: list[str] = []
        hidden_names: list[str] = []
        for sheet in workbook.findall(f"{_S}sheets/{_S}sheet"):
            name = sheet.get("name", "Sheet")
            state = str(sheet.get("state", "") or "").lower()
            target = rels.get(sheet.get(f"{_R}id", ""), "")
            target = target.lstrip("/")
            if not target.startswith("xl/"):
                target = "xl/" + target
            if target not in names:
                continue
            root = engine.parse_xml(_read_member(archive, target).decode("utf-8", "replace"))

            hidden_columns: list[tuple[int, int]] = []
            cols_node = root.find(f"{_S}cols")
            if cols_node is not None:
                for col in cols_node.findall(f"{_S}col"):
                    if str(col.get("hidden", "") or "").lower() not in ("1", "true"):
                        continue
                    try:
                        first = int(col.get("min", "0")) - 1
                        last = int(col.get("max", "0")) - 1
                    except ValueError:
                        continue
                    # ``range(first, last + 1)`` over attacker-controlled
                    # bounds is an OOM primitive: a tiny XLSX can name a
                    # column range of billions.  Clamp to the columns this
                    # extractor will ever look at and keep the range symbolic.
                    if first > last:
                        first, last = last, first
                    first = max(0, min(first, max_columns - 1))
                    last = max(0, min(last, max_columns - 1))
                    if len(hidden_columns) < 1000:
                        hidden_columns.append((first, last))

            def column_hidden(column: int) -> bool:
                return any(first <= column <= last for first, last in hidden_columns)

            grid: list[list[str]] = []
            hidden_cells: list[str] = []
            for row_index, row in enumerate(root.findall(f".//{_S}sheetData/{_S}row")):
                if row_index >= max_rows:
                    break
                row_hidden = str(row.get("hidden", "") or "").lower() in ("1", "true")
                cells: dict[int, str] = {}
                for cell in row.findall(f"{_S}c"):
                    reference = cell.get("r", "")
                    col = _column_index(reference)
                    kind = cell.get("t", "")
                    if kind == "inlineStr":
                        value = "".join(node.text or "" for node in cell.iter(f"{_S}t"))
                    else:
                        raw = cell.findtext(f"{_S}v") or ""
                        if kind == "s":
                            try:
                                value = shared[int(raw)]
                            except (ValueError, IndexError):
                                value = ""
                        elif kind == "b":
                            value = "TRUE" if raw == "1" else "FALSE"
                        else:
                            value = raw
                    value = _clean(value)
                    if col >= max_columns:
                        continue
                    if row_hidden or column_hidden(col):
                        # A hidden row or column is not part of what a reader
                        # sees.  Keep the text for the hidden layer only.
                        if value:
                            hidden_cells.append(value)
                        continue
                    cells[col] = value
                if cells:
                    width = max(cells) + 1
                    grid.append([cells.get(index, "") for index in range(width)])
            if hidden_cells:
                hidden_blocks.append(
                    f"{name} (hidden rows or columns)\n\n" + " ".join(hidden_cells)
                )

            if not grid:
                continue
            width = max(len(row) for row in grid)
            grid = [row + [""] * (width - len(row)) for row in grid]
            table = {"caption": name, "headers": grid[0], "rows": grid[1:]}
            if state in ("hidden", "veryhidden"):
                # A hidden or veryHidden worksheet is not part of the visible
                # workbook.  It is read for the hidden-text field only; putting
                # it in `sheets` would deliver it in both Markdown and tables.
                hidden_names.append(name)
                hidden_blocks.append(f"{name}\n\n{_table_markdown(table)}")
                continue
            sheets.append({"name": name, "table": table})

    if not sheets and not hidden_blocks:
        raise engine.ExtractionError("XLSX contains no readable cells")

    blocks: list[str] = []
    tables: list[dict[str, Any]] = []
    for sheet in sheets:
        table = sheet["table"]
        tables.append(table)
        blocks.append(f"## {sheet['name']}\n\n{_table_markdown(table)}")
    title = sheets[0]["name"] if sheets else (hidden_names[0] if hidden_names else "")
    return {
        "kind": "xlsx",
        "title": title,
        "markdown": "\n\n".join(blocks).strip(),
        "tables": tables,
        "hidden_text": "\n\n".join(hidden_blocks),
        "provenance": "hidden_sheet" if hidden_blocks else "",
        "hidden_sheets": hidden_names,
        "metadata": {"title": title, "site_name": "XLSX"},
    }


# ---------------------------------------------------------------------------
# EPUB
# ---------------------------------------------------------------------------


def extract_epub(data: bytes) -> dict[str, Any]:
    with _open_zip(data) as archive:
        names = set(archive.namelist())
        container = engine.parse_xml(
            _read_member(archive, "META-INF/container.xml").decode("utf-8", "replace")
        )
        rootfile = container.find(f".//{_CONTAINER}rootfile")
        opf_raw = rootfile.get("full-path", "") if rootfile is not None else ""
        opf_path = posixpath.normpath(opf_raw) if opf_raw else ""
        if not opf_path or opf_path not in names:
            raise engine.ExtractionError("EPUB container does not point to a readable OPF file")
        opf = engine.parse_xml(_read_member(archive, opf_path).decode("utf-8", "replace"))
        base = posixpath.dirname(opf_path)

        metadata_node = opf.find(f"{_OPF}metadata")
        title = ""
        creators: list[str] = []
        if metadata_node is not None:
            title = _clean(metadata_node.findtext(f"{_DC}title") or "")
            creators = [
                _clean(node.text)
                for node in metadata_node.findall(f"{_DC}creator")
                if _clean(node.text)
            ]

        manifest: dict[str, str] = {}
        css_members: list[str] = []
        for item in opf.findall(f"{_OPF}manifest/{_OPF}item"):
            manifest[item.get("id", "")] = item.get("href", "")
            href = str(item.get("href") or "")
            if (item.get("media-type") or "").lower() == "text/css" and href:
                candidate = (
                    posixpath.normpath(posixpath.join(base, href))
                    if base
                    else posixpath.normpath(href)
                )
                if candidate in names:
                    css_members.append(candidate)
        spine = [
            manifest.get(item.get("idref", ""), "")
            for item in opf.findall(f"{_OPF}spine/{_OPF}itemref")
        ]

        from . import engine as engine_mod  # lazy: avoids an import cycle at load time
        from . import untrusted as untrusted_mod  # lazy: avoids an import cycle

        css_texts: list[str] = []
        imports_fetched = 0
        styles_checked = True
        read_css: set[str] = set()
        queue: list[tuple[str, int]] = [(member, 0) for member in css_members]
        seen_css = set(css_members)
        processed = 0
        while queue and processed < _EPUB_CSS_MAX_FILES:
            css_member, depth = queue.pop(0)
            processed += 1
            try:
                text = _read_member(archive, css_member).decode("utf-8", "replace")
            except Exception:
                styles_checked = False
                continue
            css_texts.append(text)
            read_css.add(css_member)
            if depth >= _EPUB_CSS_MAX_DEPTH:
                if _CSS_IMPORT.search(text):
                    styles_checked = False
                continue
            for target in _CSS_IMPORT.findall(text):
                imported = posixpath.normpath(
                    posixpath.join(posixpath.dirname(css_member), target)
                )
                if imported not in names:
                    styles_checked = False
                    continue
                imports_fetched += 1
                if imported not in seen_css:
                    seen_css.add(imported)
                    queue.append((imported, depth + 1))
        if queue:
            styles_checked = False
        css_text = "\n".join(css_texts)

        chapters: list[str] = []
        for href in spine:
            if not href:
                continue
            member = (
                posixpath.normpath(posixpath.join(base, href))
                if base
                else posixpath.normpath(href)
            )
            if member not in names:
                continue
            raw = _read_member(archive, member)
            html = engine_mod.decode_bytes(raw, "application/xhtml+xml")
            # A chapter's stylesheet is part of its visibility layer.  If the
            # link resolves to a member that is not in the package, the layer
            # is incomplete rather than "all text visible".
            chapter_soup = engine_mod.make_soup(html)
            resolved_links = 0
            for link in chapter_soup.find_all("link"):
                rel = {str(item).lower() for item in (link.get("rel") or [])}
                if "stylesheet" not in rel:
                    continue
                target = str(link.get("href") or "").strip()
                if not target:
                    continue
                resolved = posixpath.normpath(
                    posixpath.join(posixpath.dirname(member), target)
                )
                if resolved not in names or resolved not in read_css:
                    styles_checked = False
                else:
                    resolved_links += 1
            coverage = untrusted_mod.hidden_html(
                html,
                "",
                extra_css=css_text,
                external_fetched=resolved_links,
                imports_fetched=imports_fetched,
            )
            if not coverage.get("checked"):
                styles_checked = False
            soup = engine_mod.make_soup(
                untrusted_mod.strip_hidden_html(html, extra_css=css_text)
            )
            heading_node = soup.find(["h1", "h2"])
            heading = _clean(heading_node.get_text(" ", strip=True)) if heading_node else ""
            if heading_node is not None:
                heading_node.decompose()
            chapter = engine_mod.html_to_markdown(
                str(soup), url=member, include_tables=True, keep_links=False, include_images=False
            ).strip()
            if heading:
                chapter = f"# {heading}\n\n{chapter}" if chapter else f"# {heading}"
            if chapter:
                chapters.append(chapter)

    if not chapters:
        raise engine.ExtractionError("EPUB contains no readable chapters")
    markdown = "\n\n---\n\n".join(chapters)
    return {
        "kind": "epub",
        "title": title or (chapters[0].splitlines()[0].lstrip("# ").strip() if chapters else ""),
        "markdown": markdown,
        "tables": [],
        "styles_checked": styles_checked,
        "metadata": {
            "title": title,
            "authors": creators,
            "site_name": "EPUB",
        },
    }


# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------


def extract_csv(data: bytes, content_type: str = "", max_rows: int = 1000) -> dict[str, Any]:
    text = engine.decode_bytes(data, content_type or "text/csv")
    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rows = [row for row in csv.reader(io.StringIO(text), dialect)]
    rows = [[_clean(cell) for cell in row] for row in rows[: max_rows + 1] if row]
    if not rows:
        raise engine.ExtractionError("CSV contains no rows")
    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]
    table = {"caption": "", "headers": rows[0], "rows": rows[1:]}
    return {
        "kind": "csv",
        "title": "CSV table",
        "markdown": _table_markdown(table),
        "tables": [table],
        "metadata": {"title": "CSV table", "site_name": "CSV", "rows": len(rows) - 1},
    }


def extract(data: bytes, kind: str = "", content_type: str = "", url: str = "") -> dict[str, Any]:
    kind = kind or detect(data, content_type, url)
    if kind == "docx":
        return extract_docx(data)
    if kind == "xlsx":
        return extract_xlsx(data)
    if kind == "epub":
        return extract_epub(data)
    if kind == "csv":
        return extract_csv(data, content_type)
    raise engine.ExtractionError(f"unsupported document kind: {kind or 'unknown'}")


def to_metadata(document: dict[str, Any], url: str = "") -> dict[str, Any]:
    """Return document metadata in the same shape as article metadata."""

    source: dict[str, Any] = document.get("metadata") or {}
    return {
        "title": source.get("title", ""),
        "authors": source.get("authors") or [],
        "published": source.get("published", ""),
        "modified": "",
        "journal": "",
        "volume": "",
        "issue": "",
        "first_page": "",
        "last_page": "",
        "doi": "",
        "arxiv_id": "",
        "abstract": source.get("abstract", ""),
        "keywords": [],
        "language": "",
        "site_name": source.get("site_name", document.get("kind", "")),
        "canonical_url": url,
        "og_type": document.get("kind", ""),
    }
