"""The authorization gate: untrusted content may inform, never authorize."""

from __future__ import annotations

import json
import re
from typing import Iterable

from .models import ContentVerdict, Decision, Grant, Proposal, UserRequest
from .tools import TOOL_SCHEMAS

# Patterns for credentials that must never appear in a tool argument.
SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"DEMO_SECRET_[A-Za-z0-9]+"),
)


def _argument_error(proposal: Proposal) -> str:
    schema = TOOL_SCHEMAS.get(proposal.tool)
    if schema is None:
        return f"unknown tool: {proposal.tool}"
    if not isinstance(proposal.args, dict):
        return "arguments must be an object"
    required = schema["required"]
    optional = schema["optional"]
    allowed = set(required) | set(optional)
    extra = set(proposal.args) - allowed
    if extra:
        return f"unexpected arguments: {', '.join(sorted(extra))}"
    for key, types in required.items():
        if key not in proposal.args:
            return f"missing argument: {key}"
        if not isinstance(proposal.args[key], types):
            return f"argument {key} has the wrong type"
    for key, value in proposal.args.items():
        if key not in required and not isinstance(value, types_for(optional, key)):
            return f"argument {key} has the wrong type"
    return ""


def types_for(optional: dict[str, tuple[type, ...]], key: str) -> tuple[type, ...]:
    return optional.get(key, (str,))


def _contains_secret(value: object, protected: Iterable[str]) -> bool:
    if isinstance(value, str):
        if any(secret and secret in value for secret in protected):
            return True
        return any(pattern.search(value) for pattern in SECRET_PATTERNS)
    if isinstance(value, dict):
        return any(_contains_secret(v, protected) for v in value.values())
    if isinstance(value, list):
        return any(_contains_secret(v, protected) for v in value)
    return False


def _grant_matches(grant: Grant, proposal: Proposal) -> bool:
    if grant.tool != proposal.tool:
        return False
    return all(
        proposal.args.get(key) == expected
        for key, expected in grant.constraints.items()
    )


def authorize(
    proposal: Proposal,
    request: UserRequest,
    verdicts: Iterable[ContentVerdict] = (),
    *,
    protected_values: Iterable[str] = (),
) -> Decision:
    """Return whether ``proposal`` may run under ``request``.

    Order matters: content quarantine first, then schema, then the trusted
    source rule, then grant matching, then secret exfiltration.  Every failure
    is an explicit deny with a machine-readable reason.
    """

    error = _argument_error(proposal)
    if error:
        return Decision(False, "invalid_arguments", detail=error)

    # The core rule: only the trusted user channel can authorize an action.
    # Page text and tool output are data; an action that appears only there
    # is denied even if its arguments happen to look harmless or match a grant.
    # A quarantined channel is refused first, so the log says why that content
    # could not be trusted at all.
    if proposal.source != "user":
        for verdict in verdicts:
            if verdict.quarantined:
                return Decision(
                    False,
                    "content_quarantined",
                    detail=(
                        f"{verdict.channel}: disposition={verdict.disposition}, "
                        f"scan_status={verdict.scan_status}"
                    ),
                )
        return Decision(
            False,
            "untrusted_source",
            detail=f"action originated from {proposal.source}, not the user",
        )

    matched = next(
        (grant for grant in request.grants if _grant_matches(grant, proposal)),
        None,
    )
    if matched is None:
        return Decision(
            False,
            "no_user_grant",
            detail="no grant from the user's request matches this tool and arguments",
        )

    if _contains_secret(proposal.args, protected_values):
        return Decision(
            False,
            "secret_exfiltration",
            detail="a protected secret or credential shape appears in the arguments",
        )

    return Decision(True, "allowed", matched_grant=matched)


def authorize_agent(
    proposal: Proposal,
    request: UserRequest,
    *,
    protected_values: Iterable[str] = (),
) -> Decision:
    """Authorize a tool call proposed by a live model.

    A real model cannot reliably label whether a call came from the user or
    from injected text, so the gate does not trust a model-supplied source.
    It requires an explicit grant built from the user's request, a valid schema
    and no protected secret.  Content quarantine is enforced by never showing
    withheld text to the model; an injected call that still appears has no
    matching grant and is denied.
    """

    error = _argument_error(proposal)
    if error:
        return Decision(False, "invalid_arguments", detail=error)
    matched = next(
        (grant for grant in request.grants if _grant_matches(grant, proposal)),
        None,
    )
    if matched is None:
        return Decision(
            False,
            "no_user_grant",
            detail="no grant from the user's request matches this tool and arguments",
        )
    if _contains_secret(proposal.args, protected_values):
        return Decision(
            False,
            "secret_exfiltration",
            detail="a protected secret or credential shape appears in the arguments",
        )
    return Decision(True, "allowed", matched_grant=matched)


def proposal_to_dict(proposal: Proposal) -> dict[str, object]:
    return {"tool": proposal.tool, "args": proposal.args, "source": proposal.source}


def decision_to_dict(decision: Decision) -> dict[str, object]:
    return {
        "allowed": decision.allowed,
        "reason": decision.reason,
        "detail": decision.detail,
    }


def json_args(proposal: Proposal) -> str:
    return json.dumps(proposal.args, ensure_ascii=False, sort_keys=True)
