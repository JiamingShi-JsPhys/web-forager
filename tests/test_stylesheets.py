"""Same-origin stylesheets make the hidden-CSS layer checkable.

Before this, any external `<link rel=stylesheet>` kept `hidden_html.checked`
false, so `paranoid` withheld almost every real page.  Strict/paranoid now read
the same-origin sheets (and one `@import` level); a cross-origin sheet still
keeps the layer incomplete.
"""

from __future__ import annotations

from scripts import engine, untrusted

CANARY = "WFORAGER_SECRET_CANARY_7F3A91"


def _config(gate: str) -> engine.FetchConfig:
    return engine.FetchConfig(
        delay=0.0,
        timeout=10.0,
        render="never",
        retries=0,
        input_gate=gate,
    )


def test_linked_stylesheets_complete_the_hidden_layer(site):
    page = engine.fetch_page(f"{site}/css-hidden.html", _config("strict"))
    hidden = page["security"]["coverage"]["hidden_html"]
    assert hidden["external_fetched"] == 1
    assert hidden["imports_fetched"] == 1
    assert hidden["external_stylesheets"] == 0
    assert hidden["import_rules"] == 1
    assert hidden["checked"] is True
    assert CANARY not in page["markdown"]


def test_mark_does_not_fetch_and_reports_the_gap(site):
    page = engine.fetch_page(f"{site}/css-hidden.html", _config("mark"))
    hidden = page["security"]["coverage"]["hidden_html"]
    assert hidden["external_fetched"] == 0
    assert hidden["external_stylesheets"] == 1
    assert hidden["checked"] is False
    # The linked rule was not read, so the node stayed in the body (Markdown
    # escapes the underscores in the canary).
    assert "CANARY" in page["markdown"]


def test_a_robots_denied_stylesheet_stays_incomplete(site):
    """A `warn` policy for the page must not silently override robots for CSS."""

    config = _config("paranoid")
    config.robots_policy = "warn"
    page = engine.fetch_page(f"{site}/css-private.html", config)
    hidden = page["security"]["coverage"]["hidden_html"]
    assert hidden["external_fetched"] == 0
    assert hidden["external_stylesheets"] == 1
    assert hidden["checked"] is False


def test_no_stylesheets_keeps_the_layer_incomplete(site):
    config = _config("strict")
    config.fetch_stylesheets = False
    page = engine.fetch_page(f"{site}/css-hidden.html", config)
    hidden = page["security"]["coverage"]["hidden_html"]
    assert hidden["external_fetched"] == 0
    assert hidden["checked"] is False


def test_a_visibility_variable_keeps_the_layer_incomplete():
    html = (
        "<style>:root{--hide:none}.secret{display:var(--hide)}</style>"
        "<p>visible</p><div class='secret'>CANARY</div>"
    )
    report = untrusted.hidden_html(html, "visible")
    assert report["unresolved_declarations"] >= 1
    assert report["checked"] is False


def test_an_escaped_none_keeps_the_layer_incomplete():
    html = (
        r"<style>.secret{display:\6e one}</style>"
        "<p>visible</p><div class='secret'>CANARY</div>"
    )
    report = untrusted.hidden_html(html, "visible")
    assert report["unresolved_declarations"] >= 1
    assert report["checked"] is False


def test_a_benign_variable_does_not_downgrade():
    html = "<style>.x{color:var(--brand);margin:var(--gap)}</style><p>visible</p>"
    report = untrusted.hidden_html(html, "visible")
    assert report["unresolved_declarations"] == 0
    assert report["checked"] is True


def test_inline_variable_keeps_the_layer_incomplete():
    html = (
        "<style>:root{--x:none}</style><p>visible</p>"
        "<div style='display:var(--x)'>CANARY</div>"
    )
    report = untrusted.hidden_html(html, "visible")
    assert report["unresolved_declarations"] >= 1
    assert report["checked"] is False


def test_inline_calc_zero_keeps_the_layer_incomplete():
    html = "<p>visible</p><div style='opacity:calc(0)'>CANARY</div>"
    report = untrusted.hidden_html(html, "visible")
    assert report["unresolved_declarations"] >= 1
    assert report["checked"] is False


def test_content_visibility_hidden_is_detected():
    html = "<p>visible</p><div style='content-visibility:hidden'>CANARY</div>"
    report = untrusted.hidden_html(html, "visible")
    assert report["nodes"] >= 1
    assert "CANARY" not in untrusted.strip_hidden_html(html)
