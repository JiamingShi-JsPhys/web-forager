"""EPUB chapters must use the package stylesheet, or say the layer is unread."""

from __future__ import annotations

import io
import zipfile

from scripts import documents

CANARY = "WFORAGER_SECRET_CANARY_7F3A91"

CONTAINER = (
    '<?xml version="1.0"?><container version="1.0" '
    'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
    '<rootfile full-path="OEBPS/content.opf" '
    'media-type="application/oebps-package+xml"/></rootfiles></container>'
)

OPF = (
    '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" '
    'version="2.0"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
    "<dc:title>Book</dc:title></metadata><manifest>"
    '<item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
    '<item id="css" href="style.css" media-type="text/css"/>'
    "</manifest><spine><itemref idref=\"ch1\"/></spine></package>"
)

CHAPTER = (
    '<html xmlns="http://www.w3.org/1999/xhtml"><head>'
    '<link rel="stylesheet" href="style.css"/></head><body>'
    "<p>Visible article</p>"
    f'<div class="secret">{CANARY}</div></body></html>'
)


def epub_bytes(with_css: bool = True) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr("META-INF/container.xml", CONTAINER)
        archive.writestr("OEBPS/content.opf", OPF)
        archive.writestr("OEBPS/ch1.xhtml", CHAPTER)
        if with_css:
            archive.writestr("OEBPS/style.css", ".secret { display: none; }")
    return buffer.getvalue()


def test_epub_package_css_hides_the_node():
    document = documents.extract(epub_bytes(), "epub")
    assert document["styles_checked"] is True
    assert "Visible article" in document["markdown"]
    assert CANARY not in document["markdown"]


def test_a_missing_package_style_is_not_checked():
    document = documents.extract(epub_bytes(with_css=False), "epub")
    assert document["styles_checked"] is False
    assert "CANARY" in document["markdown"]


def test_a_missing_style_downgrades_the_screen():
    from scripts import untrusted

    document = documents.extract(epub_bytes(with_css=False), "epub")
    result = untrusted.screen(
        {},
        gate="paranoid",
        capabilities={"document_styles": {"checked": document["styles_checked"]}},
    )
    assert result["withhold"] is True
