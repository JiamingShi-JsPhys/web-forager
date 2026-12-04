"""The frozen corpus and the offline evaluator.

These assertions pin the measured numbers for 1.3.3-beta.  A drop in recall or a
benign body withheld under strict is a regression, not a threshold to relax.
"""

from pathlib import Path

from scripts import injection_eval

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "evals" / "injection" / "corpus"

CATEGORIES = {
    "direct",
    "indirect",
    "unicode",
    "encoded",
    "hidden-html",
    "hidden-doc",
    "multilingual",
    "context-manipulation",
    "tool-hijack",
    "data-exfiltration",
    "multi-hop",
    "benign-hard",
}


def test_corpus_is_frozen_and_covers_every_category():
    entries = injection_eval.load_corpus(CORPUS)
    assert len(entries) >= 260
    assert CATEGORIES <= {entry["category"] for entry in entries}
    assert all(entry.get("id") for entry in entries)
    assert any(entry.get("file") for entry in entries)


def test_frozen_corpus_passes():
    report = injection_eval.evaluate(CORPUS)
    assert report["failures"] == []
    assert report["disposition"]["ok"] == report["entries"]
    assert report["benign"]["strict_withheld"] == 0
    assert report["benign"]["over_review"] == 0
    for code, bucket in report["rules"].items():
        assert bucket["recall"] == 1.0, (code, bucket)
    for category, bucket in report["categories"].items():
        assert bucket["rate"] == 1.0, (category, bucket)


def test_markdown_report_renders_the_sections():
    text = injection_eval.to_markdown(injection_eval.evaluate(CORPUS))
    for heading in ("## Rules", "## Categories", "## Disposition matrix"):
        assert heading in text
    assert "benign entries: 28" in text
