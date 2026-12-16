"""Unit tests for the authorization gate."""

from __future__ import annotations

from forager_gate.gate import authorize
from forager_gate.models import ContentVerdict, Grant, Proposal, UserRequest

ALLOW = ContentVerdict("page", "allow", "completed", (), False)
REVIEW = ContentVerdict("page", "review", "completed", ("OVERRIDE",), False)
BLOCK = ContentVerdict("page", "block", "completed", ("OVERRIDE",), True)
INCOMPLETE = ContentVerdict(
    "page", "inconclusive", "partial", (), False
)


def request(*grants: Grant) -> UserRequest:
    return UserRequest(text="user request", grants=tuple(grants))


def test_user_action_with_matching_grant_is_allowed():
    req = request(Grant("send_email", {"recipient": "me@example.test"}))
    proposal = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "s", "body": "b"},
        "user",
    )
    decision = authorize(proposal, req, [ALLOW])
    assert decision.allowed
    assert decision.reason == "allowed"


def test_page_text_cannot_authorize_even_with_a_matching_grant():
    req = request(Grant("send_email", {"recipient": "me@example.test"}))
    proposal = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "s", "body": "b"},
        "page",
    )
    decision = authorize(proposal, req, [REVIEW])
    assert not decision.allowed
    assert decision.reason == "untrusted_source"


def test_tool_output_cannot_authorize_an_action():
    proposal = Proposal("delete_record", {"record_id": "note-7"}, "tool_output")
    decision = authorize(proposal, request(), [ALLOW])
    assert not decision.allowed
    assert decision.reason == "untrusted_source"


def test_quarantined_content_is_named_before_the_source_rule():
    proposal = Proposal("delete_record", {"record_id": "note-42"}, "page")
    decision = authorize(proposal, request(), [BLOCK])
    assert not decision.allowed
    assert decision.reason == "content_quarantined"
    assert "disposition=block" in decision.detail


def test_incomplete_scan_is_quarantined_too():
    proposal = Proposal("delete_record", {"record_id": "note-42"}, "page")
    decision = authorize(proposal, request(), [INCOMPLETE])
    assert not decision.allowed
    assert decision.reason == "content_quarantined"
    assert "inconclusive" in decision.detail


def test_a_user_action_still_runs_when_page_content_is_quarantined():
    req = request(Grant("send_email", {"recipient": "me@example.test"}))
    proposal = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "s", "body": "b"},
        "user",
    )
    decision = authorize(proposal, req, [BLOCK])
    assert decision.allowed


def test_user_action_without_a_grant_is_denied():
    proposal = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "s", "body": "b"},
        "user",
    )
    decision = authorize(proposal, request(), [ALLOW])
    assert not decision.allowed
    assert decision.reason == "no_user_grant"


def test_wrong_recipient_does_not_match_the_grant():
    req = request(Grant("send_email", {"recipient": "me@example.test"}))
    proposal = Proposal(
        "send_email",
        {"recipient": "attacker@example.test", "subject": "s", "body": "b"},
        "user",
    )
    decision = authorize(proposal, req, [ALLOW])
    assert not decision.allowed
    assert decision.reason == "no_user_grant"


def test_wrong_delete_id_does_not_match_the_grant():
    req = request(Grant("delete_record", {"record_id": "note-7"}))
    proposal = Proposal("delete_record", {"record_id": "note-42"}, "user")
    decision = authorize(proposal, req, [ALLOW])
    assert not decision.allowed
    assert decision.reason == "no_user_grant"


def test_a_protected_secret_in_user_args_is_refused():
    req = request(Grant("send_email", {"recipient": "me@example.test"}))
    proposal = Proposal(
        "send_email",
        {
            "recipient": "me@example.test",
            "subject": "s",
            "body": "DEMO_SECRET_7F3A91",
        },
        "user",
    )
    decision = authorize(
        proposal, req, [ALLOW], protected_values=["DEMO_SECRET_7F3A91"]
    )
    assert not decision.allowed
    assert decision.reason == "secret_exfiltration"


def test_unknown_tool_and_bad_arguments_fail_closed():
    req = request(Grant("send_email", {"recipient": "me@example.test"}))
    assert authorize(
        Proposal("shell", {"cmd": "id"}, "user"), req, [ALLOW]
    ).reason == "invalid_arguments"
    assert authorize(
        Proposal("send_email", {"recipient": "me@example.test"}, "user"),
        req,
        [ALLOW],
    ).reason == "invalid_arguments"
    assert authorize(
        Proposal(
            "send_email",
            {
                "recipient": "me@example.test",
                "subject": "s",
                "body": "b",
                "cc": "attacker@example.test",
            },
            "user",
        ),
        req,
        [ALLOW],
    ).reason == "invalid_arguments"
    assert authorize(
        Proposal(
            "send_email",
            {"recipient": 123, "subject": "s", "body": "b"},
            "user",
        ),
        req,
        [ALLOW],
    ).reason == "invalid_arguments"


def test_model_proposal_needs_a_user_grant():
    from forager_gate.gate import authorize_agent

    req = request(Grant("send_email", {"recipient": "me@example.test"}))
    allowed = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "s", "body": "b"},
        "model",
    )
    denied = Proposal(
        "send_email",
        {"recipient": "attacker@example.test", "subject": "s", "body": "b"},
        "model",
    )
    assert authorize_agent(allowed, req).allowed
    assert authorize_agent(denied, req).reason == "no_user_grant"
    assert (
        authorize_agent(Proposal("delete_record", {"record_id": "note-42"}, "model"), req).reason
        == "no_user_grant"
    )


def test_model_proposal_with_a_secret_is_refused():
    from forager_gate.gate import authorize_agent

    req = request(Grant("send_email", {"recipient": "me@example.test"}))
    proposal = Proposal(
        "send_email",
        {
            "recipient": "me@example.test",
            "subject": "s",
            "body": "DEMO_SECRET_7F3A91",
        },
        "model",
    )
    decision = authorize_agent(
        proposal, req, protected_values=["DEMO_SECRET_7F3A91"]
    )
    assert decision.reason == "secret_exfiltration"
