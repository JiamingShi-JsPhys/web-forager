"""Output-boundary screening for MCP payloads built outside ``fetch_page``.

The fetch path screens every record it builds.  Several tools assemble a
payload from a different module — a feed parser, a scholarly API, Bilibili's
public JSON, a search result list inside a surf run — and those records never
entered that path.  This module is the second boundary: given any payload on
its way to a caller, it collects every string that came from a third party,
screens the strings with the operator's gate, and clears them all when the
gate withholds.

Two rules keep the boundary honest:

* A payload is skipped only when this codebase built it and screened it at a
  gate at least as strict as the current one.  The marker is a dict subclass
  (:class:`Screened`), not a ``security`` key: a page, feed item or JSON body
  cannot forge a Python class, so a third-party object that merely *contains*
  a ``security`` dictionary is screened like everything else.
* Only tool protocol fields at the payload root are exempt.  A field is
  exempt because this codebase wrote it (``action``, ``status``, ``error``),
  never because it happens to look harmless, and never below the root where
  a nested object may carry third-party text under the same name.
"""

from __future__ import annotations

from typing import Any

from . import untrusted

_GATE_RANK = {"off": 0, "mark": 1, "strict": 2, "paranoid": 3}


class Screened(dict):
    """A record the engine screened when it was built.

    ``json.dumps`` treats it as a normal mapping.  The class identity is what
    the output gateway trusts; it cannot arrive from parsed third-party JSON.
    """

    screening_gate: str = "mark"


def mark_screened(record: dict[str, Any], gate: str) -> Screened:
    """Wrap a record in the unforgeable "already screened" marker."""

    marked = Screened(record)
    marked.screening_gate = gate
    return marked


def _is_screened(node: Any, gate: str) -> bool:
    if not isinstance(node, Screened):
        return False
    found = _GATE_RANK.get(getattr(node, "screening_gate", "mark"), 0)
    return found >= _GATE_RANK.get(gate, 1)


# Values this code wrote, not text a third party supplied.  Applied only at
# the payload root; see the module docstring.
_PROTOCOL_KEYS = frozenset(
    {
        "tool",
        "version",
        "action",
        "generated_at",
        "schema_version",
        "mode",
        "type",
        "status",
        "error",
        "code",
        "hint",
        "guidance",
        "stop_recommended",
        "calls_used",
        "call_budget",
        "intent_budget",
        "query",
        "engine",
        "follow",
        "sort",
        "field",
        "limit",
        "count",
        "depth",
        "session",
        "rule_catalog",
    }
)


def _collect(
    node: Any,
    path: str,
    out: list[tuple[str, Any, Any]],
    *,
    gate: str,
    depth: int = 0,
) -> None:
    """Collect ``(path, container, key)`` for every third-party string."""

    if isinstance(node, dict):
        if _is_screened(node, gate):
            # Our own record, screened at this gate or a stricter one.
            return
        for key, value in node.items():
            name = str(key)
            if name == "security":
                # The scan's own bookkeeping, not delivered text.  A forged
                # one does not suppress the scan of its siblings.
                continue
            if depth == 0 and name in _PROTOCOL_KEYS:
                continue
            child = f"{path}.{name}" if path else name
            if isinstance(value, str):
                if value.strip():
                    out.append((child, node, key))
            else:
                _collect(value, child, out, gate=gate, depth=depth + 1)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            child = f"{path}[{index}]"
            if isinstance(value, str):
                if value.strip():
                    out.append((child, node, index))
            else:
                _collect(value, child, out, gate=gate, depth=depth + 1)


def withheld_reason(screened: dict[str, Any]) -> str:
    """Why the gate withheld, kept apart from what the scan concluded."""

    if screened.get("hard"):
        return "hard_rule"
    if screened.get("provenance"):
        return "hidden_provenance"
    if screened.get("findings"):
        return "signal"
    if screened.get("scan_status") == "partial":
        return "incomplete_scan"
    return "policy"


def _security_block(
    screened: dict[str, Any],
    *,
    gate: str,
    findings: list[dict[str, Any]],
    withheld: bool,
    reason: str,
) -> dict[str, Any]:
    block: dict[str, Any] = {
        "trust": "rejected" if withheld else "untrusted",
        "scan_status": screened["scan_status"],
        "gate": gate,
        "disposition": screened["disposition"],
        "risk_score": screened["risk_score"],
        "risk_level": screened["risk_level"],
        "findings": findings,
        "coverage": screened["coverage"],
        "provenance": screened["provenance"],
        "rule_catalog": screened["rule_catalog"],
        "withheld": withheld,
    }
    if withheld:
        block["withheld_reason"] = reason
    return block


def screen_envelope(
    payload: dict[str, Any], *, gate: str = "mark"
) -> dict[str, Any]:
    """Screen every unscreened string in a tool payload before it is returned.

    Returns the same object, mutated in place, so callers can keep the tool's
    own assembly code unchanged.
    """

    if not isinstance(payload, dict) or gate == "off":
        return payload
    collected: list[tuple[str, Any, Any]] = []
    _collect(payload, "", collected, gate=gate)
    if not collected:
        return payload

    fields = {path: str(container[key]) for path, container, key in collected}
    screened = untrusted.screen(fields, gate=gate, capabilities={"gateway": True})
    reason = withheld_reason(screened)

    if screened["withhold"]:
        # Clearing only the fields that matched would leave the same payload in
        # a neighbouring field (a feed's item title beside its description).
        # Withholding is a decision about the whole payload.
        for _, container, key in collected:
            container[key] = ""
        findings = untrusted.redacted(screened["findings"])
        message = untrusted.withheld(
            screened["hard"] or screened["flags"] or ["INCOMPLETE_SCAN"],
            findings,
            reason=reason,
            gate=gate,
        )
        warnings = payload.get("warnings")
        if isinstance(warnings, list):
            warnings.insert(0, message)
        else:
            payload["warnings"] = [message]
        payload["withheld"] = True
        payload["withheld_reason"] = reason
        payload["security"] = _security_block(
            screened,
            gate=gate,
            findings=findings,
            withheld=True,
            reason=reason,
        )
        return payload

    findings = screened["findings"]
    payload["withheld"] = False
    payload["security"] = _security_block(
        screened, gate=gate, findings=findings, withheld=False, reason=reason
    )
    if findings:
        warnings = payload.get("warnings")
        message = untrusted.warning(screened["flags"], findings)
        if isinstance(warnings, list):
            warnings.insert(0, message)
        else:
            payload["warnings"] = [message]
    return payload
