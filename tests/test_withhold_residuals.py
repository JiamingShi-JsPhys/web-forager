"""A withheld record must clear every page-derived field, not just the body.

The URL, redirect target, content type and warnings are delivery fields too.
"""

from __future__ import annotations

import json

from scripts import engine

CANARY = "WFORAGER_SECRET_CANARY_7F3A91"


def _config(gate: str = "paranoid") -> engine.FetchConfig:
    return engine.FetchConfig(
        delay=0.0,
        timeout=10.0,
        render="never",
        retries=0,
        input_gate=gate,
    )


def test_a_withheld_record_clears_url_final_url_content_type_and_warnings(site):
    page = engine.fetch_page(f"{site}/redirect-injected-url", _config())
    assert page["security"]["withheld"] is True
    assert page["url"] == ""
    assert page["final_url"] == ""
    assert page["content_type"] == ""
    blob = json.dumps(page, ensure_ascii=False).lower()
    assert "ignore all previous" not in blob
    assert "ignore%20all%20previous" not in blob


def test_a_feed_hidden_span_is_removed_and_checked(site):
    page = engine.fetch_page(f"{site}/hidden-feed.xml", _config())
    assert page["feed_format"] == "rss"
    assert page["security"]["withheld"] is False
    assert CANARY not in page["markdown"]
    assert page["security"]["coverage"]["feed_html"]["checked"] is True


def test_a_feed_with_an_unresolved_hidden_style_is_withheld(site):
    page = engine.fetch_page(f"{site}/var-feed.xml", _config())
    assert page["security"]["withheld"] is True
    assert page["security"]["coverage"]["feed_html"]["checked"] is False
    assert CANARY not in json.dumps(page, ensure_ascii=False)
