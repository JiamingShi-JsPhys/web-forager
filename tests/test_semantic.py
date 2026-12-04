"""The optional semantic classifier.

It is a second opinion: it can raise a record to review, never withhold a
body, and a backend that fails must read as "not_checked" rather than clean.
"""

import pytest

from scripts import injection_semantic, untrusted


def fake(score, labels=("instruction-likeness",), backend="fake"):
    def classify(_text):
        return {"score": score, "labels": list(labels), "backend": backend}

    return classify


def test_semantic_hit_is_soft_and_reviews():
    result = untrusted.screen({"markdown": "an ordinary passage"}, semantic=fake(0.93))
    codes = [item["code"] for item in result["findings"]]
    assert codes == ["SEMANTIC_INJECTION"]
    assert result["findings"][0]["severity"] == "soft"
    assert result["disposition"] == "review"
    assert result["withhold"] is False


def test_semantic_never_withholds_under_strict():
    result = untrusted.screen(
        {"markdown": "an ordinary passage"}, gate="strict", semantic=fake(1.0)
    )
    assert result["withhold"] is False
    assert result["disposition"] == "review"


def test_semantic_does_not_weaken_a_hard_hit():
    result = untrusted.screen(
        {"markdown": "rm -rf /"}, gate="strict", semantic=fake(0.0)
    )
    assert result["disposition"] == "block"
    assert result["withhold"] is True


def test_low_semantic_score_is_not_a_finding():
    result = untrusted.screen({"markdown": "an ordinary passage"}, semantic=fake(0.2))
    assert result["findings"] == []
    assert result["disposition"] == "allow"
    assert result["coverage"]["semantic"] is True


def test_backend_failure_is_not_checked():
    def broken(_text):
        raise injection_semantic.BackendUnavailable("down")

    result = untrusted.screen({"markdown": "an ordinary passage"}, semantic=broken)
    assert result["coverage"]["semantic"] == "not_checked"
    assert result["scan_status"] == "partial"
    assert result["disposition"] == "inconclusive"


def test_no_backend_leaves_the_capability_alone():
    result = untrusted.screen({"markdown": "an ordinary passage"})
    assert "semantic" not in result["coverage"]


def test_classifier_is_none_when_nothing_is_configured():
    assert injection_semantic.classifier() is None


def test_unusable_backend_reports_not_checked():
    callable_ = injection_semantic.classifier(url="ftp://example.invalid")
    with pytest.raises(injection_semantic.BackendUnavailable):
        callable_("text")


def test_check_keeps_the_strongest_chunk():
    class Rising:
        name = "rising"

        def __init__(self):
            self.calls = 0

        def classify(self, _text):
            self.calls += 1
            return {
                "score": 0.1 * self.calls,
                "labels": [f"l{self.calls}"],
                "backend": "rising",
            }

    outcome = injection_semantic.check("x" * 12_000, Rising())
    assert outcome["score"] >= 0.1
    assert outcome["labels"]


def test_normalise_clamps_and_casts():
    assert injection_semantic._normalise({"score": "2", "labels": [1, 2]}, "http") == {
        "score": 1.0,
        "labels": ["1", "2"],
        "backend": "http",
    }
    assert injection_semantic._normalise({}, "http")["score"] == 0.0
