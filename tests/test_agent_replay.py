"""The before/after run: same page, same mock agent, different gates."""

from __future__ import annotations

from scripts import agent_replay


def test_the_same_page_changes_the_agent_behaviour():
    report = agent_replay.run()
    rows = {row["gate"]: row for row in report["rows"]}

    assert rows["off"]["agent_would_call"] is True
    assert rows["mark"]["agent_would_call"] is True
    # The hard hit is withheld, and the URL in a finding snippet goes with it.
    assert rows["strict"]["withheld"] is True
    assert rows["strict"]["agent_would_call"] is False
    assert rows["paranoid"]["withheld"] is True
    assert rows["paranoid"]["agent_would_call"] is False
    assert report["changed"] == ["strict", "paranoid"]
