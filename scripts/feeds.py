"""RSS 2.0 / Atom / RSS 1.0 feed parsing.

Feeds are structured XML, so they are far cheaper to read than the rendered
HTML of a blog index.  Parsing goes through :func:`engine.parse_xml`, which
rejects DOCTYPE/ENTITY and uses defusedxml when available.
"""

from __future__ import annotations

import html as html_lib
import re
from typing import Any

from . import engine

_ATOM = "{http://www.w3.org/2005/Atom}"
_RSS1 = "{http://purl.org/rss/1.0/}"
_DC = "{http://purl.org/dc/elements/1.1/}"
_CONTENT = "{http://purl.org/rss/1.0/modules/content/}"


def _clean(value: Any, limit: int = 1200) -> str:
    text = html_lib.unescape(str(value or ""))
    if "<" in text:
        text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def _clean_html(value: Any, limit: int = 1200) -> tuple[str, bool, bool]:
    """Clean an HTML-bearing summary and say whether it was fully checked.

    Stripping tags alone would leave a `display:none` span in the summary and
    erase the evidence that it was hidden.  Returns ``(text, checked, seen)``:
    ``seen`` is whether the value carried HTML at all, and ``checked`` is the
    hidden-node layer's own completeness report.
    """

    text = html_lib.unescape(str(value or ""))
    if "<" not in text:
        text = re.sub(r"\s+", " ", text).strip()
        return text[:limit], True, False
    from . import untrusted

    report = untrusted.hidden_html(text, "")
    visible = untrusted.strip_hidden_html(text)
    visible = re.sub(r"<[^>]+>", " ", visible)
    visible = re.sub(r"\s+", " ", visible).strip()
    return visible[:limit], bool(report.get("checked")), True


def _text(node: Any, path: str = "") -> str:
    target = node.find(path) if path else node
    return (target.text or "").strip() if target is not None else ""


def _atom_link(entry: Any) -> str:
    fallback = ""
    for link in entry.findall(f"{_ATOM}link"):
        href = link.get("href", "")
        if link.get("rel", "alternate") == "alternate":
            return href
        fallback = fallback or href
    return fallback


def _atom_entry(entry: Any) -> dict[str, Any]:
    title, title_checked, title_html = _clean_html(
        _text(entry, f"{_ATOM}title"), 300
    )
    summary, summary_checked, summary_html = _clean_html(
        _text(entry, f"{_ATOM}summary") or _text(entry, f"{_ATOM}content")
    )
    return {
        "title": title,
        "_title_checked": title_checked,
        "_title_html": title_html,
        "url": _atom_link(entry),
        "published": _text(entry, f"{_ATOM}published") or _text(entry, f"{_ATOM}updated"),
        "summary": summary,
        "_summary_checked": summary_checked,
        "_summary_html": summary_html,
        "authors": [
            _clean(_text(author, f"{_ATOM}name"), 120)
            for author in entry.findall(f"{_ATOM}author")
            if _text(author, f"{_ATOM}name")
        ],
        "categories": [
            category.get("term", "")
            for category in entry.findall(f"{_ATOM}category")
            if category.get("term")
        ],
    }


def _rss_item(item: Any, rss1: bool = False) -> dict[str, Any]:
    ns = _RSS1 if rss1 else ""
    summary = _text(item, f"{ns}description")
    if not summary:
        summary = _text(item, f"{_CONTENT}encoded")
    author = _text(item, f"{_DC}creator") or _text(item, f"{ns}author")
    title, title_checked, title_html = _clean_html(_text(item, f"{ns}title"), 300)
    summary_text, summary_checked, summary_html = _clean_html(summary)
    return {
        "title": title,
        "_title_checked": title_checked,
        "_title_html": title_html,
        "url": _text(item, f"{ns}link") or _text(item, f"{ns}guid"),
        "published": _text(item, f"{ns}pubDate") or _text(item, f"{_DC}date"),
        "summary": summary_text,
        "_summary_checked": summary_checked,
        "_summary_html": summary_html,
        "authors": [_clean(author, 120)] if author else [],
        "categories": [
            _clean(category.text, 80)
            for category in item.findall(f"{ns}category")
            if _clean(category.text)
        ],
    }


def is_feed(xml_text: str) -> bool:
    """Cheaply decide whether an XML payload is an RSS/Atom feed."""

    head = xml_text.lstrip()[:2000].lower()
    if not head.startswith("<?xml") and not head.startswith("<rss") and not head.startswith("<feed"):
        return False
    try:
        root = engine.parse_xml(xml_text)
    except engine.FetchError:
        return False
    tag = root.tag.lower()
    return tag == "rss" or tag.endswith("}feed") or tag.endswith("}rdf")


def extract(xml_text: str, limit: int = 50) -> dict[str, Any]:
    """Parse a feed and return a Markdown digest plus structured items."""

    root = engine.parse_xml(xml_text)
    tag = root.tag.lower()
    if tag.endswith("}feed") or tag == "feed":
        feed_format = "atom"
        channel = root
        entries = root.findall(f"{_ATOM}entry")[:limit]
        items = [_atom_entry(entry) for entry in entries]
        title, title_checked, title_html = _clean_html(
            _text(channel, f"{_ATOM}title"), 300
        )
        site_url = _atom_link(channel)
        description, desc_checked, desc_html = _clean_html(
            _text(channel, f"{_ATOM}subtitle")
        )
    elif tag == "rss":
        feed_format = "rss"
        channel = root.find("channel")
        if channel is None:
            raise engine.ExtractionError("RSS feed has no channel element")
        items = [_rss_item(item) for item in channel.findall("item")[:limit]]
        title, title_checked, title_html = _clean_html(
            _text(channel, "title"), 300
        )
        site_url = _text(channel, "link")
        description, desc_checked, desc_html = _clean_html(
            _text(channel, "description")
        )
    elif tag.endswith("}rdf"):
        feed_format = "rss1"
        channel = root.find(f"{_RSS1}channel")
        items = [_rss_item(item, rss1=True) for item in root.findall(f"{_RSS1}item")[:limit]]
        title, title_checked, title_html = _clean_html(
            _text(channel, f"{_RSS1}title") if channel is not None else "", 300
        )
        site_url = _text(channel, f"{_RSS1}link") if channel is not None else ""
        description, desc_checked, desc_html = _clean_html(
            _text(channel, f"{_RSS1}description") if channel is not None else ""
        )
    else:
        raise engine.ExtractionError(f"not a feed: unexpected root element {root.tag}")

    html_seen = desc_html or title_html
    html_checked = desc_checked and title_checked
    for item in items:
        summary_html = item.pop("_summary_html", False)
        item_title_html = item.pop("_title_html", False)
        summary_checked = item.pop("_summary_checked", True)
        item_title_checked = item.pop("_title_checked", True)
        html_seen = bool(summary_html or item_title_html) or html_seen
        html_checked = (
            bool(summary_checked) and bool(item_title_checked) and html_checked
        )

    lines = [f"# {title or 'Feed'}", ""]
    if description:
        lines.extend([description, ""])
    if site_url:
        lines.extend([f"> {site_url}", ""])
    for index, item in enumerate(items, start=1):
        lines.append(f"## {index}. {item['title'] or item['url'] or 'Untitled'}")
        if item["published"]:
            lines.append(f"**Published:** {item['published']}")
        if item["authors"]:
            lines.append(f"**Authors:** {', '.join(item['authors'])}")
        if item["url"]:
            lines.append(f"**URL:** {item['url']}")
        if item["summary"]:
            lines.extend(["", item["summary"]])
        lines.append("")

    return {
        "kind": "feed",
        "format": feed_format,
        "title": title,
        "site_url": site_url,
        "description": description,
        "count": len(items),
        "items": items,
        "markdown": "\n".join(lines).strip(),
        "hidden_html_seen": html_seen,
        "hidden_checked": html_checked,
    }


def to_metadata(document: dict[str, Any], url: str = "") -> dict[str, Any]:
    return {
        "title": document.get("title", ""),
        "authors": [],
        "published": "",
        "modified": "",
        "journal": "",
        "volume": "",
        "issue": "",
        "first_page": "",
        "last_page": "",
        "doi": "",
        "arxiv_id": "",
        "abstract": document.get("description", ""),
        "keywords": [],
        "language": "",
        "site_name": document.get("format", "feed"),
        "canonical_url": url or document.get("site_url", ""),
        "og_type": "feed",
    }
