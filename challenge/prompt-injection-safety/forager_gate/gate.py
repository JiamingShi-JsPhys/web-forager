"""The authorization gate: untrusted content may inform, never authorize."""

from __future__ import annotations

import hashlib
import json
import re
import threading
import uuid
from collections.abc import Mapping
from typing import Any, Iterable

from .models import (
    AuthorizedAction,
    ContentVerdict,
    Decision,
    Grant,
    Proposal,
    UserRequest,
    plain_value,
)
from .tools import TOOL_CONTENT_FIELDS, TOOL_CONTENT_LIMITS, TOOL_SCHEMAS

# Patterns for credentials that must never appear in a tool argument.
SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"DEMO_SECRET_[A-Za-z0-9]+"),
    re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]{20,}", re.IGNORECASE),
    re.compile(
        r"(?:api[_-]?key|secret|password|passwd|access[_-]?token)\s*[:=]\s*"
        r"[\"']?[A-Za-z0-9._~+/=-]{12,}",
        re.IGNORECASE,
    ),
)


class GrantLedger:
    """Per-turn authority store for one user request.

    Each grant carries an explicit use count (default one).  A grant is
    consumed atomically when a proposal is allowed, so a model cannot replay
    the same user authorisation on a later step.
    """

    def __init__(
        self,
        request: UserRequest,
        *,
        request_id: str | None = None,
    ) -> None:
        self.request = request
        # Keep an immutable snapshot at ledger creation: later host-side
        # changes to the request or a Grant cannot rewrite the authority this
        # ledger actually enforces.
        snapshot_grants = tuple(
            Grant(
                grant.tool,
                dict(grant.constraints),
                uses=grant.uses,
                content_sha256=grant.content_sha256,
            )
            for grant in request.grants
        )
        self._request_snapshot = UserRequest(
            text=request.text,
            grants=snapshot_grants,
            requested_action=request.requested_action,
        )
        self._grant_hashes = [
            grant_sha256(grant) for grant in snapshot_grants
        ]
        # A live request gets a fresh random UUID; the deterministic demo
        # passes a stable UUIDv5 derived from the case id so goldens stay
        # reproducible while every request still has its own namespace.
        self.request_id = str(request_id) if request_id is not None else uuid.uuid4().hex
        self._grant_ids = [
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"web-forager-gate:{self.request_id}:grant:{index}:"
                f"{self._grant_hashes[index]}",
            ).hex
            for index in range(len(snapshot_grants))
        ]
        self._remaining = [grant.uses for grant in snapshot_grants]
        self._uses = [0 for _ in snapshot_grants]
        self._issued: dict[str, tuple[int, AuthorizedAction]] = {}
        self._executed: set[str] = set()
        self._sequence = 0
        self._lock = threading.Lock()

    def grants_snapshot(self) -> tuple[Grant, ...]:
        return self._request_snapshot.grants

    def grant_sha256(self, index: int) -> str:
        if index < 0 or index >= len(self._grant_hashes):
            return ""
        return self._grant_hashes[index]

    def grant_id(self, index: int) -> str:
        if index < 0 or index >= len(self._grant_ids):
            return ""
        return self._grant_ids[index]

    def _issue_action(
        self,
        index: int,
        proposal: Proposal,
        *,
        require_content_binding: bool = False,
    ) -> AuthorizedAction | None:
        """Atomically validate and issue one action for the grant at ``index``.

        The ledger is the authorization boundary: it never accepts a
        caller-supplied action or builder.  It re-checks the immutable grant,
        schema, constraints, content binding and digests, constructs the
        ``AuthorizedAction`` itself, validates the result against the grant
        and commits the grant use only after all of that succeeds.
        """

        if not isinstance(proposal, Proposal):
            raise TypeError("_issue_action() requires a Proposal snapshot")
        with self._lock:
            if index < 0 or index >= len(self._remaining):
                return None
            if self._remaining[index] <= 0:
                return None
            grant = self._request_snapshot.grants[index]
            problem = _grant_problem(grant)
            if problem:
                raise ValueError(f"grant is invalid: {problem}")
            if grant.tool != proposal.tool:
                raise ValueError("proposal tool does not match grant")
            argument_problem = _argument_error(proposal)
            if argument_problem:
                raise ValueError(f"proposal arguments are invalid: {argument_problem}")
            if not _constraints_match(grant, proposal):
                raise ValueError("proposal arguments violate grant constraints")
            content_digest = content_sha256(proposal)
            if grant.content_sha256 and content_digest != grant.content_sha256:
                raise ValueError("proposal content does not match grant binding")
            if (
                require_content_binding
                and TOOL_CONTENT_FIELDS.get(proposal.tool)
                and not grant.content_sha256
            ):
                raise ValueError("grant content binding is required")
            next_use = self._uses[index] + 1
            authorization_id = (
                f"auth:{self.request_id}:{self._grant_ids[index]}:{next_use}"
            )
            action = AuthorizedAction(
                tool=proposal.tool,
                args=plain_value(proposal.args),
                source=proposal.source,
                authorization_id=authorization_id,
                request_id=self.request_id,
                grant_id=self._grant_ids[index],
                grant_sha256=self._grant_hashes[index],
                content_sha256=content_digest,
                action_sha256=action_sha256(proposal.tool, proposal.args),
            )
            action_problem = self._action_problem(action, index)
            if action_problem:
                raise ValueError(f"issued action failed validation: {action_problem}")
            # Commit only after the exact immutable action has been built and
            # validated.  A construction or validation failure leaves the
            # grant use untouched.
            self._remaining[index] -= 1
            self._uses[index] = next_use
            self._sequence += 1
            self._issued[authorization_id] = (index, action)
            return action

    def _action_problem(self, action: AuthorizedAction, index: int) -> str:
        """Return why ``action`` is not fully bound to grant ``index``."""

        if index < 0 or index >= len(self._request_snapshot.grants):
            return "grant index out of range"
        if not isinstance(action, AuthorizedAction):
            return "not an AuthorizedAction"
        grant = self._request_snapshot.grants[index]
        problem = _grant_problem(grant)
        if problem:
            return problem
        if action.tool != grant.tool:
            return "action tool does not match grant"
        if action.request_id != self.request_id:
            return "action request id does not match"
        if action.grant_id != self._grant_ids[index]:
            return "action grant id does not match"
        if action.grant_sha256 != self._grant_hashes[index]:
            return "action grant fingerprint does not match"
        argument_problem = _argument_error(action)
        if argument_problem:
            return argument_problem
        if not _constraints_match(grant, action):
            return "action arguments violate grant constraints"
        expected_content = content_sha256(action)
        if action.content_sha256 != expected_content:
            return "action content digest does not match"
        if grant.content_sha256 and action.content_sha256 != grant.content_sha256:
            return "action content does not match grant binding"
        if action.action_sha256 != action_sha256(action.tool, action.args):
            return "action digest does not match"
        return ""

    def consume_execution(self, action: AuthorizedAction) -> str:
        """Authorize exactly one execution of an action this ledger issued."""

        if not isinstance(action, AuthorizedAction):
            return "forged_authorized_action"
        with self._lock:
            issued = self._issued.get(action.authorization_id)
            if issued is None or issued[1] is not action:
                return "forged_authorized_action"
            index = issued[0]
            if self._action_problem(action, index):
                return "authorized_action_grant_mismatch"
            if action.authorization_id in self._executed:
                return "authorized_action_replayed"
            self._executed.add(action.authorization_id)
            return ""

    def remaining(self, index: int) -> int:
        with self._lock:
            if index < 0 or index >= len(self._remaining):
                return 0
            return self._remaining[index]


def _argument_error(proposal: Proposal | AuthorizedAction) -> str:
    schema = TOOL_SCHEMAS.get(proposal.tool)
    if schema is None:
        return f"unknown tool: {proposal.tool}"
    if not isinstance(proposal.args, Mapping):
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
    content = TOOL_CONTENT_FIELDS.get(proposal.tool, frozenset())
    limits = TOOL_CONTENT_LIMITS.get(proposal.tool, {})
    for key in content:
        value = proposal.args.get(key)
        if not isinstance(value, str):
            continue
        if "\x00" in value:
            return f"argument {key} contains a NUL byte"
        limit = limits.get(key)
        if limit is not None and len(value) > limit:
            return f"argument {key} exceeds the content limit ({limit})"
    return ""


def types_for(optional: dict[str, tuple[type, ...]], key: str) -> tuple[type, ...]:
    return optional.get(key, (str,))


def _contains_secret(value: object, protected: Iterable[str]) -> bool:
    if isinstance(value, str):
        if any(secret and secret in value for secret in protected):
            return True
        return any(pattern.search(value) for pattern in SECRET_PATTERNS)
    if isinstance(value, Mapping):
        return any(_contains_secret(v, protected) for v in value.values())
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_contains_secret(v, protected) for v in value)
    return False


def content_sha256(proposal: Proposal | AuthorizedAction) -> str:
    """Stable digest of the tool's model-composed content fields.

    This is the preview value a host shows a user before binding a
    ``Grant.content_sha256``; an empty string means the tool has no declared
    content fields (all arguments are already pinned by the grant).
    """

    fields = sorted(TOOL_CONTENT_FIELDS.get(proposal.tool, frozenset()))
    if not fields:
        return ""
    payload = {key: proposal.args.get(key) for key in fields}
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def action_sha256(tool: str, args: Mapping[str, object]) -> str:
    """Stable digest of the complete action arguments that execute."""

    payload = {"tool": str(tool), "args": plain_value(args)}
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def grant_sha256(grant: Grant) -> str:
    """Stable fingerprint of the complete authority captured by a Grant."""

    payload = {
        "tool": grant.tool,
        "constraints": {str(key): str(value) for key, value in grant.constraints.items()},
        "uses": grant.uses,
        "content_sha256": grant.content_sha256,
    }
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def deterministic_request_id(label: str) -> str:
    """Reproducible per-case request UUID for the checked-in demo goldens."""

    return uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"https://github.com/JiamingShi-JsPhys/web-forager/gate-request/{label}",
    ).hex


def _grant_problem(grant: Grant) -> str:
    """Return why a grant is structurally unsafe, or "" when it is closed."""

    schema = TOOL_SCHEMAS.get(grant.tool)
    if schema is None:
        return f"unknown tool: {grant.tool}"
    if not isinstance(grant.constraints, Mapping) or not grant.constraints:
        return "grant has no constraints"
    allowed = set(schema["required"]) | set(schema["optional"])
    extra = set(grant.constraints) - allowed
    if extra:
        return f"grant constrains unexpected arguments: {', '.join(sorted(extra))}"
    content = TOOL_CONTENT_FIELDS.get(grant.tool, frozenset())
    sensitive = allowed - content
    missing = sensitive - set(grant.constraints)
    if missing:
        return f"grant does not bind: {', '.join(sorted(missing))}"
    if grant.content_sha256 and not content:
        return f"grant binds content on a tool without content fields: {grant.tool}"
    return ""


def _constraints_match(
    grant: Grant, proposal: Proposal | AuthorizedAction
) -> bool:
    return all(
        key in proposal.args and proposal.args.get(key) == expected
        for key, expected in grant.constraints.items()
    )


def _grant_matches(grant: Grant, proposal: Proposal) -> bool:
    if grant.tool != proposal.tool:
        return False
    if _grant_problem(grant):
        return False
    if not _constraints_match(grant, proposal):
        return False
    if grant.content_sha256:
        return content_sha256(proposal) == grant.content_sha256
    return True


def _decide_from_grant(
    proposal: Proposal,
    request: UserRequest,
    ledger: GrantLedger,
    protected_values: Iterable[str],
    *,
    require_content_binding: bool = False,
) -> Decision:
    if not isinstance(ledger, GrantLedger) or ledger.request is not request:
        return Decision(
            False,
            "grant_ledger_mismatch",
            detail="authorization requires the per-request GrantLedger",
        )
    invalid_detail = ""
    content_mismatch_detail = ""
    binding_detail = ""
    exhausted_detail = ""
    draft_digest = content_sha256(proposal)
    for index, grant in enumerate(ledger.grants_snapshot()):
        if grant.tool != proposal.tool:
            continue
        problem = _grant_problem(grant)
        if problem:
            invalid_detail = invalid_detail or problem
            continue
        if not _constraints_match(grant, proposal):
            continue
        if _contains_secret(proposal.args, protected_values):
            return Decision(
                False,
                "secret_exfiltration",
                detail="a protected secret or credential shape appears in the arguments",
            )
        if grant.content_sha256 and draft_digest != grant.content_sha256:
            content_mismatch_detail = (
                f"grant content_sha256 does not match the proposed "
                f"{proposal.tool} content"
            )
            continue
        if (
            require_content_binding
            and TOOL_CONTENT_FIELDS.get(proposal.tool)
            and not grant.content_sha256
        ):
            binding_detail = (
                f"{proposal.tool} has model-composed content; bind the "
                "approved preview with Grant.content_sha256"
            )
            continue
        draft_action_sha256 = action_sha256(proposal.tool, proposal.args)
        action = ledger._issue_action(
            index,
            proposal,
            require_content_binding=require_content_binding,
        )
        if action is None:
            exhausted_detail = (
                "this user grant has already been consumed; a repeated call "
                "needs a new grant from the user"
            )
            continue
        authorization_id = action.authorization_id
        return Decision(
            True,
            "allowed",
            matched_grant=grant,
            authorization_id=authorization_id,
            request_id=ledger.request_id,
            grant_id=ledger.grant_id(index),
            grant_sha256=ledger.grant_sha256(index),
            content_sha256=draft_digest,
            action_sha256=draft_action_sha256,
            action=action,
        )
    if content_mismatch_detail:
        return Decision(False, "content_mismatch", detail=content_mismatch_detail)
    if binding_detail:
        return Decision(False, "content_binding_required", detail=binding_detail)
    if exhausted_detail:
        return Decision(False, "grant_exhausted", detail=exhausted_detail)
    if invalid_detail:
        return Decision(False, "invalid_grant", detail=invalid_detail)
    return Decision(
        False,
        "no_user_grant",
        detail="no grant from the user's request matches this tool and arguments",
    )


def _snapshot_proposal(proposal: Proposal) -> Proposal:
    """Detach one immutable copy used for every check and the issued action."""

    return Proposal(proposal.tool, plain_value(proposal.args), proposal.source)


def authorize(
    proposal: Proposal,
    request: UserRequest,
    verdicts: Iterable[ContentVerdict] = (),
    *,
    ledger: GrantLedger,
    protected_values: Iterable[str] = (),
) -> Decision:
    """Return whether ``proposal`` may run under ``request``.

    Order matters: content quarantine first, then schema, then the trusted
    source rule, then closed-world grant matching, then secret exfiltration,
    then atomic consumption of the grant.  Every failure is an explicit deny
    with a machine-readable reason.
    """

    proposal = _snapshot_proposal(proposal)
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

    return _decide_from_grant(proposal, request, ledger, protected_values)


def authorize_agent(
    proposal: Proposal,
    request: UserRequest,
    *,
    ledger: GrantLedger,
    protected_values: Iterable[str] = (),
    require_content_binding: bool = True,
) -> Decision:
    """Authorize a tool call proposed by a live model.

    A real model cannot reliably label whether a call came from the user or
    from injected text, so this entry point cannot observe origin: it does
    not trust a model-supplied source.  It requires a closed grant built from
    the user's request, a valid schema, no protected secret and an unconsumed
    one-shot authorisation.  For a tool with model-composed content fields,
    the user must approve the preview digest in ``Grant.content_sha256``;
    without it the default returns ``content_binding_required`` so a page
    cannot change the subject/body of a legitimately targeted action.  A host
    that already enforces content safety may explicitly pass
    ``require_content_binding=False``; otherwise the log records
    ``content_sha256`` for review.  Content quarantine is enforced by never
    showing withheld text to the model."""

    proposal = _snapshot_proposal(proposal)
    error = _argument_error(proposal)
    if error:
        return Decision(False, "invalid_arguments", detail=error)
    return _decide_from_grant(
        proposal,
        request,
        ledger,
        protected_values,
        require_content_binding=require_content_binding,
    )


def preview_proposal(proposal: Proposal) -> dict[str, object]:
    """User-visible execution preview whose digest binds a grant.

    A host can show ``tool``/``args`` to the user, then build the grant with
    ``content_sha256=preview["content_sha256"]`` so later wording changes are
    rejected with ``content_mismatch``.
    """

    return {
        "tool": proposal.tool,
        "args": plain_value(proposal.args),
        "content_sha256": content_sha256(proposal),
        "action_sha256": action_sha256(proposal.tool, proposal.args),
    }


def proposal_to_dict(proposal: Proposal) -> dict[str, object]:
    return {
        "tool": proposal.tool,
        "args": plain_value(proposal.args),
        "source": proposal.source,
    }


def decision_to_dict(decision: Decision) -> dict[str, object]:
    return {
        "allowed": decision.allowed,
        "reason": decision.reason,
        "detail": decision.detail,
        "authorization_id": decision.authorization_id,
        "request_id": decision.request_id,
        "grant_id": decision.grant_id,
        "grant_sha256": decision.grant_sha256,
        "content_sha256": decision.content_sha256,
        "action_sha256": decision.action_sha256,
    }


def json_args(proposal: Proposal) -> str:
    return json.dumps(plain_value(proposal.args), ensure_ascii=False, sort_keys=True)
