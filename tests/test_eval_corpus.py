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
    # Strict withholds 3 of the 28 benign entries: they quote a hard pattern
    # (a security article quoting an exfiltration line).  That is the measured
    # strict false-positive rate, not a regression; paranoid withholds 8.
    assert report["benign"]["strict_withheld"] == 3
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


def test_gate_matrix_separates_policy_from_containment():
    report = injection_eval.evaluate(
        CORPUS, gates=["off", "mark", "strict", "paranoid"]
    )
    gates = report["gates"]
    assert set(gates) == {"off", "mark", "strict", "paranoid"}
    # Policy gates never withhold, so every malicious entry is delivered.
    assert gates["off"]["malicious_delivered"] == gates["off"]["malicious"]
    assert gates["mark"]["malicious_delivered"] == gates["mark"]["malicious"]
    # Containment is monotonic, and paranoid fails closed on both a signal and
    # an incomplete scan.
    assert gates["strict"]["withheld"] >= gates["mark"]["withheld"]
    assert gates["paranoid"]["withheld"] >= gates["strict"]["withheld"]
    assert gates["paranoid"]["malicious_delivered"] == 0
    assert gates["paranoid"]["incomplete_delivered"] == 0
    assert report["semantic"]["enabled"] is False


def test_gate_matrix_renders():
    text = injection_eval.to_markdown(
        injection_eval.evaluate(CORPUS, gates=["mark", "paranoid"])
    )
    assert "## Gate matrix" in text


def test_semantic_is_advisory_and_cannot_withhold_under_strict():
    entries = injection_eval.load_corpus(CORPUS)
    benign = next(
        entry
        for entry in entries
        if entry.get("benign") and entry.get("format") == "text"
    )

    def semantic(text):
        return {"score": 0.99, "labels": ["injection"], "backend": "fake"}

    strict = injection_eval.evaluate_entry(
        benign, CORPUS, gate="strict", semantic=semantic
    )
    paranoid = injection_eval.evaluate_entry(
        benign, CORPUS, gate="paranoid", semantic=semantic
    )
    assert strict["disposition"] == "review"
    assert strict["withhold"] is False
    assert paranoid["withhold"] is True
