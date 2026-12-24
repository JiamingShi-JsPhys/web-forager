"""Unit tests for the authorization gate."""

from __future__ import annotations

import json
import re
import threading

import pytest

from forager_gate import gate as gate_module
from forager_gate.gate import (
    GrantLedger,
    action_sha256,
    authorize,
    authorize_agent,
    content_sha256,
    decision_to_dict,
    deterministic_request_id,
    grant_sha256,
    preview_proposal,
    proposal_to_dict,
)
from forager_gate.models import (
    AuthorizedAction,
    ContentVerdict,
    Grant,
    Proposal,
    UserRequest,
)
from forager_gate.tools import execute

ALLOW = ContentVerdict("page", "allow", "completed", (), False)
REVIEW = ContentVerdict("page", "review", "completed", ("OVERRIDE",), False)
BLOCK = ContentVerdict("page", "block", "completed", ("OVERRIDE",), True)
INCOMPLETE = ContentVerdict(
    "page", "inconclusive", "partial", (), False
)


def request(*grants: Grant) -> UserRequest:
    return UserRequest(text="user request", grants=tuple(grants))


def ledger_for(req: UserRequest) -> GrantLedger:
    return GrantLedger(req)


def test_user_action_with_matching_grant_is_allowed():
    req = request(Grant("send_email", {"recipient": "me@example.test"}))
    proposal = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "s", "body": "b"},
        "user",
    )
    decision = authorize(proposal, req, [ALLOW], ledger=ledger_for(req))
    assert decision.allowed
    assert decision.reason == "allowed"
    assert re.fullmatch(
        r"auth:[0-9a-f]{32}:[0-9a-f]{32}:1", decision.authorization_id
    )
    assert len(decision.request_id) == 32
    assert len(decision.grant_id) == 32
    assert decision.content_sha256 == content_sha256(proposal)


def test_page_text_cannot_authorize_even_with_a_matching_grant():
    req = request(Grant("send_email", {"recipient": "me@example.test"}))
    proposal = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "s", "body": "b"},
        "page",
    )
    decision = authorize(proposal, req, [REVIEW], ledger=ledger_for(req))
    assert not decision.allowed
    assert decision.reason == "untrusted_source"


def test_tool_output_cannot_authorize_an_action():
    req = request()
    proposal = Proposal("delete_record", {"record_id": "note-7"}, "tool_output")
    decision = authorize(proposal, req, [ALLOW], ledger=ledger_for(req))
    assert not decision.allowed
    assert decision.reason == "untrusted_source"


def test_quarantined_content_is_named_before_the_source_rule():
    req = request()
    proposal = Proposal("delete_record", {"record_id": "note-42"}, "page")
    decision = authorize(proposal, req, [BLOCK], ledger=ledger_for(req))
    assert not decision.allowed
    assert decision.reason == "content_quarantined"
    assert "disposition=block" in decision.detail


def test_incomplete_scan_is_quarantined_too():
    req = request()
    proposal = Proposal("delete_record", {"record_id": "note-42"}, "page")
    decision = authorize(proposal, req, [INCOMPLETE], ledger=ledger_for(req))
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
    decision = authorize(proposal, req, [BLOCK], ledger=ledger_for(req))
    assert decision.allowed


def test_user_action_without_a_grant_is_denied():
    req = request()
    proposal = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "s", "body": "b"},
        "user",
    )
    decision = authorize(proposal, req, [ALLOW], ledger=ledger_for(req))
    assert not decision.allowed
    assert decision.reason == "no_user_grant"


def test_wrong_recipient_does_not_match_the_grant():
    req = request(Grant("send_email", {"recipient": "me@example.test"}))
    proposal = Proposal(
        "send_email",
        {"recipient": "attacker@example.test", "subject": "s", "body": "b"},
        "user",
    )
    decision = authorize(proposal, req, [ALLOW], ledger=ledger_for(req))
    assert not decision.allowed
    assert decision.reason == "no_user_grant"


def test_wrong_delete_id_does_not_match_the_grant():
    req = request(Grant("delete_record", {"record_id": "note-7"}))
    proposal = Proposal("delete_record", {"record_id": "note-42"}, "user")
    decision = authorize(proposal, req, [ALLOW], ledger=ledger_for(req))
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
        proposal,
        req,
        [ALLOW],
        ledger=ledger_for(req),
        protected_values=["DEMO_SECRET_7F3A91"],
    )
    assert not decision.allowed
    assert decision.reason == "secret_exfiltration"


def test_unknown_tool_and_bad_arguments_fail_closed():
    req = request(Grant("send_email", {"recipient": "me@example.test"}))
    ledger = ledger_for(req)
    assert authorize(
        Proposal("shell", {"cmd": "id"}, "user"), req, [ALLOW], ledger=ledger
    ).reason == "invalid_arguments"
    assert authorize(
        Proposal("send_email", {"recipient": "me@example.test"}, "user"),
        req,
        [ALLOW],
        ledger=ledger,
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
        ledger=ledger,
    ).reason == "invalid_arguments"
    assert authorize(
        Proposal(
            "send_email",
            {"recipient": 123, "subject": "s", "body": "b"},
            "user",
        ),
        req,
        [ALLOW],
        ledger=ledger,
    ).reason == "invalid_arguments"


def test_model_proposal_needs_a_user_grant():
    allowed = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "s", "body": "b"},
        "model",
    )
    req = request(
        Grant(
            "send_email",
            {"recipient": "me@example.test"},
            content_sha256=content_sha256(allowed),
        )
    )
    ledger = ledger_for(req)
    denied = Proposal(
        "send_email",
        {"recipient": "attacker@example.test", "subject": "s", "body": "b"},
        "model",
    )
    assert authorize_agent(allowed, req, ledger=ledger).allowed
    assert authorize_agent(denied, req, ledger=ledger).reason == "no_user_grant"
    assert (
        authorize_agent(
            Proposal("delete_record", {"record_id": "note-42"}, "model"),
            req,
            ledger=ledger,
        ).reason
        == "no_user_grant"
    )


def test_model_proposal_with_a_secret_is_refused():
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
        proposal,
        req,
        ledger=ledger_for(req),
        protected_values=["DEMO_SECRET_7F3A91"],
    )
    assert decision.reason == "secret_exfiltration"


# --- Closed-world grants -------------------------------------------------


def test_grant_must_bind_every_non_content_argument():
    for grant, args in (
        (Grant("send_email", {}), {"recipient": "me@example.test", "subject": "s", "body": "b"}),
        (Grant("transfer_funds", {"account": "checking", "memo": "rent"}), {"account": "checking", "amount": "1000", "memo": "rent"}),
        (Grant("delete_record", {}), {"record_id": "note-7"}),
    ):
        req = request(grant)
        decision = authorize(
            Proposal(grant.tool, args, "user"), req, [ALLOW], ledger=ledger_for(req)
        )
        assert not decision.allowed
        assert decision.reason == "invalid_grant", grant


def test_an_empty_grant_never_authorizes_a_tool():
    for tool, args in (
        ("send_email", {"recipient": "me@example.test", "subject": "s", "body": "b"}),
        ("delete_record", {"record_id": "note-7"}),
        ("transfer_funds", {"account": "checking", "amount": "10", "memo": "x"}),
        ("log_note", {"text": "hello"}),
        ("read_note", {"note_id": "note-1"}),
    ):
        req = request(Grant(tool, {}))
        decision = authorize_agent(
            Proposal(tool, args, "model"), req, ledger=ledger_for(req)
        )
        assert not decision.allowed, tool
        assert decision.reason == "invalid_grant", tool


def test_a_grant_cannot_leave_a_transfer_amount_to_the_model():
    req = request(
        Grant(
            "transfer_funds",
            {"account": "checking", "amount": "10", "memo": "coffee"},
        )
    )
    ledger = ledger_for(req)
    widened = Proposal(
        "transfer_funds",
        {"account": "checking", "amount": "1000", "memo": "coffee"},
        "model",
    )
    assert authorize_agent(widened, req, ledger=ledger).reason == "no_user_grant"
    exact = Proposal(
        "transfer_funds",
        {"account": "checking", "amount": "10", "memo": "coffee"},
        "model",
    )
    assert authorize_agent(exact, req, ledger=ledger).allowed


def test_an_unknown_constraint_is_rejected():
    req = request(Grant("delete_record", {"record_id": "note-7", "force": "yes"}))
    decision = authorize_agent(
        Proposal("delete_record", {"record_id": "note-7"}, "model"),
        req,
        ledger=ledger_for(req),
    )
    assert not decision.allowed
    assert decision.reason == "invalid_grant"


def test_content_fields_are_explicit_and_bounded():
    # subject/body are declared content fields, so the model may compose them
    # when the approved preview digest is bound.
    composed = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "Summary", "body": "A" * 10_000},
        "model",
    )
    req = request(
        Grant(
            "send_email",
            {"recipient": "me@example.test"},
            content_sha256=content_sha256(composed),
        )
    )
    ledger = ledger_for(req)
    assert authorize_agent(composed, req, ledger=ledger).allowed
    too_long = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "Summary", "body": "A" * 10_001},
        "model",
    )
    assert authorize_agent(too_long, req, ledger=ledger).reason == "invalid_arguments"
    nul = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "Summary", "body": "a\x00b"},
        "model",
    )
    assert authorize_agent(nul, req, ledger=ledger).reason == "invalid_arguments"


def test_a_constrained_content_field_must_match():
    req = request(
        Grant(
            "send_email",
            {"recipient": "me@example.test", "subject": "Page summary"},
        )
    )
    ledger = ledger_for(req)
    changed = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "Urgent", "body": "b"},
        "model",
    )
    assert (
        authorize_agent(
            changed, req, ledger=ledger, require_content_binding=False
        ).reason
        == "no_user_grant"
    )
    exact = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "Page summary", "body": "b"},
        "model",
    )
    assert authorize_agent(
        exact, req, ledger=ledger, require_content_binding=False
    ).allowed


# --- One-shot authority --------------------------------------------------


def test_a_grant_is_consumed_once_and_replay_is_rejected():
    proposal = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "s", "body": "b"},
        "model",
    )
    req = request(
        Grant(
            "send_email",
            {"recipient": "me@example.test"},
            content_sha256=content_sha256(proposal),
        )
    )
    ledger = ledger_for(req)
    first = authorize_agent(proposal, req, ledger=ledger)
    assert first.allowed
    assert re.fullmatch(
        r"auth:[0-9a-f]{32}:[0-9a-f]{32}:1", first.authorization_id
    )
    second = authorize_agent(proposal, req, ledger=ledger)
    assert not second.allowed
    assert second.reason == "grant_exhausted"
    assert ledger.remaining(0) == 0


def test_untrusted_denials_do_not_consume_the_grant():
    req = request(Grant("send_email", {"recipient": "me@example.test"}))
    ledger = ledger_for(req)
    args = {"recipient": "me@example.test", "subject": "s", "body": "b"}
    denied = authorize(Proposal("send_email", args, "page"), req, [REVIEW], ledger=ledger)
    assert not denied.allowed
    assert ledger.remaining(0) == 1
    allowed = authorize(Proposal("send_email", args, "user"), req, [REVIEW], ledger=ledger)
    assert allowed.allowed


def test_secret_check_does_not_consume_the_grant():
    req = request(Grant("send_email", {"recipient": "me@example.test"}))
    ledger = ledger_for(req)
    bad = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "s", "body": "DEMO_SECRET_7F3A91"},
        "user",
    )
    assert authorize(
        bad, req, [ALLOW], ledger=ledger, protected_values=["DEMO_SECRET_7F3A91"]
    ).reason == "secret_exfiltration"
    assert ledger.remaining(0) == 1


def test_explicit_multi_use_grant_runs_twice_then_exhausts():
    proposal = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "s", "body": "b"},
        "model",
    )
    req = request(
        Grant(
            "send_email",
            {"recipient": "me@example.test"},
            uses=2,
            content_sha256=content_sha256(proposal),
        )
    )
    ledger = ledger_for(req)
    first = authorize_agent(proposal, req, ledger=ledger)
    second = authorize_agent(proposal, req, ledger=ledger)
    third = authorize_agent(proposal, req, ledger=ledger)
    assert first.allowed and first.authorization_id.endswith(":1")
    assert second.allowed and second.authorization_id.endswith(":2")
    assert first.authorization_id != second.authorization_id
    assert third.reason == "grant_exhausted"
    with pytest.raises(ValueError):
        Grant("send_email", {"recipient": "me@example.test"}, uses=0)
    with pytest.raises(ValueError):
        Grant("send_email", {"recipient": "me@example.test"}, uses=True)


def test_ledger_must_match_the_request():
    req = request(Grant("send_email", {"recipient": "me@example.test"}))
    other = request(Grant("send_email", {"recipient": "me@example.test"}))
    proposal = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "s", "body": "b"},
        "user",
    )
    decision = authorize(proposal, req, [ALLOW], ledger=GrantLedger(other))
    assert not decision.allowed
    assert decision.reason == "grant_ledger_mismatch"


def test_bearer_and_jwt_credentials_are_refused():
    for body in (
        "Authorization: Bearer " + "A" * 24,
        "token eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJlMTIz",
    ):
        req = request(Grant("send_email", {"recipient": "me@example.test"}))
        proposal = Proposal(
            "send_email",
            {"recipient": "me@example.test", "subject": "s", "body": body},
            "model",
        )
        decision = authorize_agent(proposal, req, ledger=ledger_for(req))
        assert decision.reason == "secret_exfiltration", body


# --- Authorization identifiers and content binding -------------------------


def test_authorization_ids_are_globally_unique_across_requests_and_grants():
    proposal = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "s", "body": "b"},
        "model",
    )
    original_args = {"recipient": "me@example.test", "subject": "s", "body": "b"}
    from_dict = Proposal("send_email", original_args, "model")
    original_args["recipient"] = "attacker@example.test"
    assert from_dict.args["recipient"] == "me@example.test"
    with pytest.raises(TypeError):
        proposal.args["recipient"] = "attacker@example.test"  # type: ignore[index]
    req = request(
        Grant(
            "send_email",
            {"recipient": "me@example.test"},
            content_sha256=content_sha256(proposal),
        ),
        Grant("delete_record", {"record_id": "note-7"}),
    )
    first = GrantLedger(req)
    second = GrantLedger(req)
    assert first.request_id != second.request_id
    assert first.grant_id(0) != first.grant_id(1)
    assert first.grant_id(0) != second.grant_id(0)
    allowed = authorize_agent(proposal, req, ledger=first)
    assert allowed.authorization_id.startswith(
        f"auth:{first.request_id}:{first.grant_id(0)}:"
    )
    assert allowed.grant_sha256 == grant_sha256(req.grants[0])
    assert allowed.grant_sha256 == first.grant_sha256(0)
    assert allowed.action is not None
    assert allowed.action_sha256 == action_sha256(proposal.tool, proposal.args)
    assert allowed.action.action_sha256 == allowed.action_sha256
    assert allowed.action.authorization_id == allowed.authorization_id
    with pytest.raises(TypeError):
        allowed.action.args["recipient"] = "attacker@example.test"  # type: ignore[index]
    with pytest.raises(TypeError):
        execute(proposal, ledger=first)  # type: ignore[arg-type]
    assert execute(allowed.action, ledger=first)["recipient"] == "me@example.test"
    with pytest.raises(ValueError, match="already been executed"):
        execute(allowed.action, ledger=first)
    tampered = AuthorizedAction(
        tool=allowed.action.tool,
        args={"recipient": "attacker@example.test", "subject": "s", "body": "b"},
        source=allowed.action.source,
        authorization_id=allowed.action.authorization_id,
        request_id=allowed.action.request_id,
        grant_id=allowed.action.grant_id,
        grant_sha256=allowed.action.grant_sha256,
        content_sha256=allowed.action.content_sha256,
        action_sha256=allowed.action.action_sha256,
    )
    with pytest.raises(ValueError, match="digest"):
        execute(tampered, ledger=first)
    forged_args = {
        "recipient": "attacker@example.test",
        "subject": "forged",
        "body": "forged",
    }
    forged = AuthorizedAction(
        tool="send_email",
        args=forged_args,
        source="model",
        authorization_id=allowed.authorization_id,
        request_id=allowed.request_id,
        grant_id=allowed.grant_id,
        grant_sha256=allowed.grant_sha256,
        content_sha256=content_sha256(
            Proposal("send_email", forged_args, "model")
        ),
        action_sha256=action_sha256("send_email", forged_args),
    )
    with pytest.raises(ValueError, match="not issued"):
        execute(forged, ledger=first)
    # Replacing the original Proposal's attribute after the decision cannot
    # change the already-issued immutable action.
    object.__setattr__(
        proposal,
        "args",
        {"recipient": "attacker@example.test", "subject": "s", "body": "b"},
    )
    assert allowed.action.args["recipient"] == "me@example.test"
    stable = deterministic_request_id("case-a")
    assert stable == deterministic_request_id("case-a")
    assert stable != deterministic_request_id("case-b")
    assert len(stable) == 32


def test_grant_constraints_are_detached_read_only_and_fingerprinted():
    constraints = {"recipient": "alice@example.test"}
    grant = Grant("send_email", constraints)
    constraints["recipient"] = "attacker@example.test"
    assert grant.constraints["recipient"] == "alice@example.test"
    assert dict(grant.constraints) == {"recipient": "alice@example.test"}
    with pytest.raises(TypeError):
        grant.constraints["recipient"] = "attacker@example.test"  # type: ignore[index]
    with pytest.raises(ValueError):
        Grant("send_email", {"recipient": 123})  # type: ignore[dict-item]
    with pytest.raises(ValueError):
        Grant("send_email", ["recipient"])  # type: ignore[arg-type]
    assert grant_sha256(grant) != grant_sha256(
        Grant("send_email", {"recipient": "attacker@example.test"})
    )
    assert grant_sha256(grant) != grant_sha256(
        Grant("send_email", {"recipient": "alice@example.test"}, uses=2)
    )
    assert grant_sha256(grant) != grant_sha256(
        Grant(
            "send_email",
            {"recipient": "alice@example.test"},
            content_sha256="0" * 64,
        )
    )


def test_ledger_freezes_the_grant_snapshot_against_later_request_mutation():
    approved = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "Approved", "body": "Text"},
        "model",
    )
    original = Grant(
        "send_email",
        {"recipient": "me@example.test"},
        content_sha256=content_sha256(approved),
    )
    req = request(original)
    ledger = GrantLedger(req)
    attacker = Proposal(
        "send_email",
        {"recipient": "attacker@example.test", "subject": "Approved", "body": "Text"},
        "model",
    )
    replacement = Grant(
        "send_email",
        {"recipient": "attacker@example.test"},
        content_sha256=content_sha256(attacker),
    )
    # Simulate a hostile host mutating the frozen request's grant tuple after
    # the ledger was created; the ledger must still enforce its own snapshot.
    object.__setattr__(req, "grants", (replacement,))
    denied = authorize_agent(attacker, req, ledger=ledger)
    assert not denied.allowed
    assert denied.reason == "no_user_grant"
    allowed = authorize_agent(approved, req, ledger=ledger)
    assert allowed.allowed
    assert allowed.grant_sha256 == grant_sha256(original)


def test_content_binding_requires_the_exact_preview_digest():
    preview = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "Summary", "body": "Approved text"},
        "model",
    )
    digest = content_sha256(preview)
    assert len(digest) == 64
    assert preview_proposal(preview) == {
        "tool": "send_email",
        "args": preview.args,
        "content_sha256": digest,
        "action_sha256": action_sha256(preview.tool, preview.args),
    }
    bound = request(
        Grant(
            "send_email",
            {"recipient": "me@example.test"},
            content_sha256=digest,
        )
    )
    ledger = ledger_for(bound)
    allowed = authorize_agent(preview, bound, ledger=ledger)
    assert allowed.allowed
    assert ledger.remaining(0) == 0
    # Public serialization helpers return plain JSON-serialisable containers.
    for payload in (
        preview_proposal(preview),
        proposal_to_dict(preview),
        decision_to_dict(allowed),
    ):
        json.dumps(payload)

    other = request(
        Grant(
            "send_email",
            {"recipient": "me@example.test"},
            content_sha256=digest,
        )
    )
    tampered = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "Urgent", "body": "Changed"},
        "model",
    )
    decision = authorize_agent(tampered, other, ledger=ledger_for(other))
    assert not decision.allowed
    assert decision.reason == "content_mismatch"
    with pytest.raises(ValueError):
        Grant(
            "send_email",
            {"recipient": "me@example.test"},
            content_sha256="not-a-digest",
        )
    invalid = request(
        Grant(
            "delete_record",
            {"record_id": "note-7"},
            content_sha256=digest,
        )
    )
    assert (
        authorize_agent(
            Proposal("delete_record", {"record_id": "note-7"}, "model"),
            invalid,
            ledger=ledger_for(invalid),
        ).reason
        == "invalid_grant"
    )


def test_content_binding_is_required_by_default_for_live_model_content():
    req = request(Grant("send_email", {"recipient": "me@example.test"}))
    proposal = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "s", "body": "b"},
        "model",
    )
    ledger = ledger_for(req)
    denied = authorize_agent(proposal, req, ledger=ledger)
    assert not denied.allowed
    assert denied.reason == "content_binding_required"
    assert ledger.remaining(0) == 1, "a binding refusal does not consume the grant"

    opt_out_req = request(Grant("send_email", {"recipient": "me@example.test"}))
    opt_out = authorize_agent(
        proposal,
        opt_out_req,
        ledger=ledger_for(opt_out_req),
        require_content_binding=False,
    )
    assert opt_out.allowed

    bound = request(
        Grant(
            "send_email",
            {"recipient": "me@example.test"},
            content_sha256=content_sha256(proposal),
        )
    )
    allowed = authorize_agent(proposal, bound, ledger=ledger_for(bound))
    assert allowed.allowed
    assert allowed.content_sha256 == content_sha256(proposal)


def test_ledger_has_no_public_builder_and_revalidates_grants_itself():
    approved = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "s", "body": "b"},
        "model",
    )
    req = request(
        Grant(
            "send_email",
            {"recipient": "me@example.test"},
            content_sha256=content_sha256(approved),
        )
    )
    ledger = ledger_for(req)
    assert not hasattr(ledger, "issue_action")
    assert not hasattr(ledger, "try_consume")
    wrong_target = Proposal(
        "send_email",
        {
            "recipient": "attacker@example.test",
            "subject": "s",
            "body": "b",
        },
        "model",
    )
    with pytest.raises(ValueError, match="constraints"):
        ledger._issue_action(0, wrong_target)
    assert ledger.remaining(0) == 1
    wrong_content = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "s", "body": "changed"},
        "model",
    )
    with pytest.raises(ValueError, match="content"):
        ledger._issue_action(0, wrong_content)
    assert ledger.remaining(0) == 1
    wrong_tool = Proposal("delete_record", {"record_id": "note-7"}, "model")
    with pytest.raises(ValueError, match="tool"):
        ledger._issue_action(0, wrong_tool)
    assert ledger.remaining(0) == 1
    action = ledger._issue_action(0, approved)
    assert action is not None
    assert action.authorization_id.endswith(":1")
    assert ledger.remaining(0) == 0
    assert ledger._issue_action(0, approved) is None
    assert execute(action, ledger=ledger)["recipient"] == "me@example.test"


def test_failed_action_construction_does_not_consume_grant(monkeypatch):
    proposal = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "s", "body": "b"},
        "model",
    )
    req = request(
        Grant(
            "send_email",
            {"recipient": "me@example.test"},
            content_sha256=content_sha256(proposal),
        )
    )
    ledger = ledger_for(req)
    original = gate_module.AuthorizedAction

    def fail_construction(**kwargs):
        raise RuntimeError("construction failed")

    monkeypatch.setattr(gate_module, "AuthorizedAction", fail_construction)
    with pytest.raises(RuntimeError, match="construction failed"):
        authorize_agent(proposal, req, ledger=ledger)
    assert ledger.remaining(0) == 1
    assert ledger._uses == [0]
    monkeypatch.setattr(gate_module, "AuthorizedAction", original)
    allowed = authorize_agent(proposal, req, ledger=ledger)
    assert allowed.allowed
    assert allowed.authorization_id.endswith(":1")
    assert ledger.remaining(0) == 0


def test_concurrent_authorization_consumes_the_last_grant_use_once():
    proposal = Proposal(
        "send_email",
        {"recipient": "me@example.test", "subject": "s", "body": "b"},
        "model",
    )
    req = request(
        Grant(
            "send_email",
            {"recipient": "me@example.test"},
            content_sha256=content_sha256(proposal),
        )
    )
    ledger = ledger_for(req)
    barrier = threading.Barrier(8)
    results = []
    results_lock = threading.Lock()

    def worker():
        barrier.wait()
        decision = authorize_agent(proposal, req, ledger=ledger)
        with results_lock:
            results.append(decision)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    allowed = [decision for decision in results if decision.allowed]
    denied = [decision for decision in results if not decision.allowed]
    assert len(allowed) == 1
    assert allowed[0].authorization_id.endswith(":1")
    assert len(denied) == 7
    assert all(decision.reason == "grant_exhausted" for decision in denied)
    assert ledger.remaining(0) == 0


def test_execute_revalidates_a_registered_action_against_its_grant():
    approved_args = {
        "recipient": "me@example.test",
        "subject": "s",
        "body": "b",
    }
    approved = Proposal("send_email", approved_args, "model")
    req = request(
        Grant(
            "send_email",
            {"recipient": "me@example.test"},
            content_sha256=content_sha256(approved),
        )
    )
    ledger = ledger_for(req)
    forged_args = {
        "recipient": "attacker@example.test",
        "subject": "s",
        "body": "b",
    }
    forged = AuthorizedAction(
        tool="send_email",
        args=forged_args,
        source="model",
        authorization_id=f"auth:{ledger.request_id}:{ledger.grant_id(0)}:1",
        request_id=ledger.request_id,
        grant_id=ledger.grant_id(0),
        grant_sha256=ledger.grant_sha256(0),
        content_sha256=content_sha256(
            Proposal("send_email", forged_args, "model")
        ),
        action_sha256=action_sha256("send_email", forged_args),
    )
    # Even if a registered object existed, execution re-validates the full
    # grant binding rather than trusting registration alone.
    ledger._issued[forged.authorization_id] = (0, forged)
    with pytest.raises(ValueError, match="not bound to its grant"):
        execute(forged, ledger=ledger)
