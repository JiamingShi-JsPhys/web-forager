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
  a nested object may carry third-party text under the same name.  A
  ``security`` key gets no special treatment either: a third party can put
  text there, and an old scan's finding snippets are attacker text until the
  current gate has cleared them.
"""

from __future__ import annotations

import json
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
    out: list[dict[str, Any]],
    *,
    gate: str,
    depth: int = 0,
) -> None:
    """Collect every third-party string, keys included.

    Each entry gets an opaque id.  The readable path is only a label: JSON
    keys can contain dots and brackets, so two different fields can produce
    the same path.  Screening is keyed by id, never by the path, so one field
    cannot overwrite another in the scan dictionary.
    """

    if isinstance(node, dict):
        if _is_screened(node, gate):
            # Our own record, screened at this gate or a stricter one.
            return
        for key, value in node.items():
            name = str(key)
            if depth == 0 and name in _PROTOCOL_KEYS:
                continue
            child = f"{path}.{name}" if path else name
            if name.strip() and depth > 0:
                # Root keys are this codebase's envelope schema, not
                # third-party data; only nested keys can come from a page.
                out.append(
                    {
                        "id": f"f{len(out)}",
                        "kind": "key",
                        "path": f"{child} (key)",
                        "container": node,
                        "key": key,
                        "text": name,
                    }
                )
            if isinstance(value, str):
                if value.strip():
                    out.append(
                        {
                            "id": f"f{len(out)}",
                            "kind": "value",
                            "path": child,
                            "container": node,
                            "key": key,
                            "text": value,
                        }
                    )
            else:
                _collect(value, child, out, gate=gate, depth=depth + 1)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            child = f"{path}[{index}]"
            if isinstance(value, str):
                if value.strip():
                    out.append(
                        {
                            "id": f"f{len(out)}",
                            "kind": "value",
                            "path": child,
                            "container": node,
                            "key": index,
                            "text": value,
                        }
                    )
            else:
                _collect(value, child, out, gate=gate, depth=depth + 1)


def _rename_key(container: dict[Any, Any], old: Any, new: str) -> None:
    """Replace a key that carried a finding, keeping the other entries."""

    items = list(container.items())
    container.clear()
    used = {key for key in items if key != old}
    candidate = new
    suffix = 2
    while candidate in used:
        candidate = f"{new}_{suffix}"
        suffix += 1
    for key, value in items:
        container[candidate if key == old else key] = value


def _scrub_residual(node: Any, needles: tuple[str, ...]) -> Any:
    """Redact any surviving copy of a withheld key, whatever field holds it.

    The deduplicated finding list decides *that* a payload is withheld; it does
    not enumerate every key that carried the text.  This walk is the last line:
    it depends on neither field ids nor coverage states, so a duplicate key, an
    unchecked key, or a key inside a nested object is still cleaned.
    """

    if isinstance(node, dict):
        for key in list(node.keys()):
            name = str(key)
            if any(needle and needle in name for needle in needles):
                value = node.pop(key)
                candidate = "[withheld]"
                index = 2
                while candidate in node:
                    candidate = f"[withheld]_{index}"
                    index += 1
                node[candidate] = _scrub_residual(value, needles)
            else:
                node[key] = _scrub_residual(node[key], needles)
        return node
    if isinstance(node, list):
        for index, item in enumerate(node):
            node[index] = _scrub_residual(item, needles)
        return node
    if isinstance(node, str):
        for needle in needles:
            if needle and needle in node:
                node = node.replace(needle, "[withheld]")
        return node
    return node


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
    payload: dict[str, Any], *, gate: str = "mark", max_findings: int | None = None
) -> dict[str, Any]:
    """Screen every unscreened string in a tool payload before it is returned.

    Returns the same object, mutated in place, so callers can keep the tool's
    own assembly code unchanged.
    """

    if not isinstance(payload, dict) or gate == "off":
        return payload
    collected: list[dict[str, Any]] = []
    _collect(payload, "", collected, gate=gate)
    if not collected:
        return payload

    by_id = {item["id"]: item for item in collected}
    fields = {item["id"]: item["text"] for item in collected}
    screen_kwargs: dict[str, Any] = {}
    if max_findings is not None:
        screen_kwargs["max_findings"] = max_findings
    screened = untrusted.screen(
        fields, gate=gate, capabilities={"gateway": True}, **screen_kwargs
    )
    hit_ids = [str(item) for item in screened.get("field_hits", [])]
    if not hit_ids:
        hit_ids = [str(finding.get("field", "")) for finding in screened["findings"]]
    bad_key_ids = {
        ident for ident in hit_ids if by_id.get(ident, {}).get("kind") == "key"
    }
    # A field the finding budget never reached has no finding to dedupe, but
    # under a fail-closed gate its key is just as untrusted.  Clean it too.
    bad_key_ids |= {
        str(ident)
        for ident, state in screened["coverage"].items()
        if state is not True and by_id.get(str(ident), {}).get("kind") == "key"
    }
    bad_key_texts = {
        str(by_id[ident].get("key", "")) for ident in bad_key_ids if ident in by_id
    }

    def safe_path(path: str) -> str:
        # A display path is built from keys; a withheld key must not survive
        # in the finding or coverage labels either.
        for text in bad_key_texts:
            if text:
                path = path.replace(text, "[withheld]")
        return path

    for finding in screened["findings"]:
        ident = str(finding.get("field", ""))
        finding["field"] = safe_path(by_id.get(ident, {}).get("path", ident))
    screened["coverage"] = {
        safe_path(by_id.get(str(name), {}).get("path", str(name))): value
        for name, value in screened["coverage"].items()
    }
    reason = withheld_reason(screened)

    if screened["withhold"]:
        # Clearing only the fields that matched would leave the same payload in
        # a neighbouring field (a feed's item title beside its description).
        # Withholding is a decision about the whole payload.
        for item in collected:
            if item["kind"] == "value":
                item["container"][item["key"]] = ""
        for ident in bad_key_ids:
            item = by_id.get(ident)
            if item is not None:
                _rename_key(item["container"], item["key"], "[withheld]")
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
        return _scrub_residual(
            payload, tuple(text for text in bad_key_texts if text)
        )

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


def screen_error(error: dict[str, Any], *, gate: str = "mark") -> dict[str, Any]:
    """Sanitise an error payload that may quote remote text.

    A tool failure can carry a ``final_url`` (possibly after a redirect) or a
    page marker.  The model gets the code and a fixed message; when the text
    screens positive, the diagnostic detail stays out of the envelope.
    """

    if gate == "off":
        return error
    parts = [
        str(error.get(name, ""))
        for name in ("message", "hint")
        if str(error.get(name, "")).strip()
    ]
    if not parts:
        return error
    screened = untrusted.screen(
        {f"error.{index}": text for index, text in enumerate(parts)},
        gate=gate,
    )
    if not screened["withhold"] and not screened["findings"]:
        return error
    blocked = dict(error)
    blocked["message"] = (
        f"request failed ({error.get('code', 'error')}); diagnostic text withheld"
    )
    blocked["hint"] = ""
    blocked["withheld"] = True
    blocked["withheld_reason"] = withheld_reason(screened)
    blocked["security"] = _security_block(
        screened,
        gate=gate,
        findings=untrusted.redacted(screened["findings"]),
        withheld=True,
        reason=withheld_reason(screened),
    )
    return blocked
