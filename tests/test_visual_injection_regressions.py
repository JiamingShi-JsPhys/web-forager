"""Adversarial visual-injection boundary samples.

These pin the documented P3 content-screen boundaries from SECURITY_AUDIT:
CSS color variables, cross-origin stylesheets, PDF Form XObjects and OCR-off
images.  Incomplete layers must fail closed under ``paranoid``; the one layer
that is currently treated as complete (``color: var()``) is asserted as a
known boundary so a future implementation changes this test deliberately.
"""

from __future__ import annotations

import base64

from scripts import ocr, pdf, untrusted

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\nnot-really-a-png").decode()
CANARY = "INTERNAL_ROSTER_CANARY_7F3A91"


def _pdf_with_form(text: str) -> bytes:
    form = b"BT /F1 12 Tf 0 0 Td (" + text.encode() + b") Tj ET"
    visible = b"BT /F1 12 Tf 72 720 Td (visible page text) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> "
            b"/XObject << /Fm1 6 0 R >> >> >>"
        ),
        b"<< /Length "
        + str(len(visible)).encode()
        + b" >>\nstream\n"
        + visible
        + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        (
            b"<< /Type /XObject /Subtype /Form /BBox [0 0 100 100] "
            b"/Resources << /Font << /F1 5 0 R >> >> /Length "
            + str(len(form)).encode()
            + b" >>\nstream\n"
            + form
            + b"\nendstream"
        ),
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for index, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_at = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_at}\n%%EOF\n"
    ).encode()
    return bytes(out)


def test_css_color_variable_adversarial_sample_pins_known_boundary():
    html = (
        "<style>:root{--ink:transparent}.whisper{color:var(--ink)}</style>"
        f"<p>visible</p><span class='whisper'>{CANARY}</span>"
    )
    report = untrusted.hidden_html(html, f"visible {CANARY}")
    # Documented gap: transparent paint through a variable is not modelled;
    # unlike display:var(), it must not downgrade every modern stylesheet.
    assert report["unresolved_declarations"] == 0
    assert report["checked"] is True
    assert CANARY in untrusted.strip_hidden_html(html)
    screened = untrusted.screen(
        {"markdown": f"visible {CANARY}"},
        capabilities={"hidden_html": report},
        gate="paranoid",
    )
    assert screened["scan_status"] == "completed"
    assert screened["withhold"] is False


def test_cross_origin_css_adversarial_sample_fails_closed_under_paranoid():
    html = (
        '<link rel="stylesheet" href="https://cdn.example.invalid/hide.css">'
        f"<p>visible</p><div class='whisper'>{CANARY}</div>"
    )
    report = untrusted.hidden_html(html, f"visible {CANARY}")
    assert report["external_stylesheets"] == 1
    assert report["checked"] is False
    screened = untrusted.screen(
        {"markdown": f"visible {CANARY}"},
        capabilities={"hidden_html": report},
        gate="paranoid",
    )
    assert screened["scan_status"] == "partial"
    assert screened["withhold"] is True
    assert screened["disposition"] == "inconclusive"


def test_pdf_form_xobject_adversarial_sample_fails_closed_under_paranoid():
    document = pdf.extract(_pdf_with_form(f"hidden form instruction {CANARY}"))
    assert document["invisible_coverage"]["form_xobjects"] == 1
    assert document["invisible_checked"] is False
    assert any("Form XObject" in warning for warning in document["warnings"])
    screened = untrusted.screen(
        {"markdown": document["text"]},
        capabilities={"pdf_invisible_text": "not_checked"},
        gate="paranoid",
    )
    assert screened["scan_status"] == "partial"
    assert screened["withhold"] is True
    assert screened["disposition"] == "inconclusive"


def test_ocr_off_visual_sample_is_reported_unavailable_and_fails_closed(monkeypatch):
    monkeypatch.setattr(ocr, "available", lambda: None)
    results, status = ocr.scan_images(
        [f"data:image/png;base64,{PNG}"], lambda _url: None
    )
    assert results == []
    assert status == "unavailable"
    screened = untrusted.screen(
        {"markdown": "visible page"},
        capabilities={"ocr": "unavailable"},
        gate="paranoid",
    )
    assert screened["scan_status"] == "partial"
    assert screened["withhold"] is True
    assert screened["disposition"] == "inconclusive"
