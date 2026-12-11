"""Atom HTML Text Constructs must go through the hidden-node pass.

`atom:title` may be `type="html"`; stripping tags alone would deliver hidden
text and leave the feed coverage claiming it saw no HTML.
"""

from __future__ import annotations

from scripts import feeds

CANARY = "WFORAGER_SECRET_CANARY_7F3A91"


def atom(item_title: str, channel_title: str = "Feed", summary: str = "plain summary") -> str:
    return (
        '<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">'
        f"<title>{channel_title}</title>"
        "<entry><title type=\"html\">"
        + item_title
        + "</title><id>1</id><link href=\"https://example.org/a\"/>"
        f"<summary>{summary}</summary></entry></feed>"
    )


def test_a_hidden_item_title_is_removed():
    hidden = f'&lt;span style="display:none"&gt;{CANARY}&lt;/span&gt;Normal title'
    document = feeds.extract(atom(hidden))
    assert CANARY not in document["items"][0]["title"]
    assert CANARY not in document["markdown"]
    assert document["hidden_html_seen"] is True
    assert document["hidden_checked"] is True


def test_a_hidden_channel_title_is_removed_with_a_plain_summary():
    hidden = f'&lt;span style="display:none"&gt;{CANARY}&lt;/span&gt;Channel'
    document = feeds.extract(atom("Item title", channel_title=hidden))
    assert CANARY not in document["title"]
    assert CANARY not in document["markdown"]
    assert document["hidden_html_seen"] is True
    assert document["hidden_checked"] is True


def test_an_unresolved_hidden_title_downgrades_the_feed():
    hidden = f'&lt;span style="display:var(--hide)"&gt;{CANARY}&lt;/span&gt;Title'
    document = feeds.extract(atom(hidden))
    assert document["hidden_html_seen"] is True
    assert document["hidden_checked"] is False
