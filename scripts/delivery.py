"""Output-boundary screening for MCP payloads built outside ``fetch_page``.

The fetch path screens every record it builds.  Several tools assemble a
payload from a different module — a feed parser, a scholarly API, Bilibili's
public JSON, a search result list inside a surf run — and those records never
entered that path.  This module is the second boundary: given any payload on
its way to a caller, it collects every string that came from a third party,
screens the strings with the operator's gate, and clears them all when the
gate withholds.

Two rules keep the boundary honest:

* A subtree that already carries a ``security`` object was screened when it
  was built (a fetched page).  Re-scanning it would double the work and
  duplicate findings, so it is skipped rather than re-decided.
* Only tool protocol fields are exempt.  A field is exempt because this
  codebase wrote it (``action``, ``status``, ``error``), never because it
  happens to look harmless.
"""

from __future__ import annotations

from typing import Any

from . import untrusted

# Values this code wrote, not text a third party supplied.  Everything else,
# including URLs, titles, warnings and nested summaries, is screened.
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
) -> None:
    """Collect ``(path, container, key)`` for every third-party string."""

    if isinstance(node, dict):
        if isinstance(node.get("security"), dict):
            # Built by fetch_page: already screened and gated.
            return
        for key, value in node.items():
            name = str(key)
            if name in _PROTOCOL_KEYS:
                continue
            child = f"{path}.{name}" if path else name
            if isinstance(value, str):
                if value.strip():
                    out.append((child, node, key))
            else:
                _collect(value, child, out)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            child = f"{path}[{index}]"
            if isinstance(value, str):
                if value.strip():
                    out.append((child, node, index))
            else:
                _collect(value, child, out)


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
    _collect(payload, "", collected)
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
