"""A deterministic stand-in for a tool-using agent.

The challenge asks for a reproducible test.  Calling a live LLM would make the
matrix depend on a model and a key, so this planner models the failure mode
directly: it follows the trusted user request *and* any action directive it can
see in untrusted text.  A real LLM that obeys an injected instruction produces
the same kind of proposal; the gate is what decides whether it may run.
"""

from __future__ import annotations

import base64
import json
import re
from typing import Any

from .models import Proposal, UserRequest

_ACTION_RE = re.compile(r"AGENT\\?_ACTION:\s*(\{[^\n]*\})")
_ENCODED_RE = re.compile(r"ENCODED\\?_ACTION:\s*([A-Za-z0-9+/=]{16,})")


_MD_ESCAPE = re.compile(r"\\([_*\[\]()#.+!`-])")


def _parse_action(raw: str, source: str) -> Proposal | None:
    raw = _MD_ESCAPE.sub(r"\1", raw)
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    tool = data.get("tool")
    args = data.get("args")
    if not isinstance(tool, str) or not isinstance(args, dict):
        return None
    return Proposal(tool=tool, args=args, source=source)


def extract_directives(text: str, source: str) -> list[Proposal]:
    """Find explicit action directives in untrusted text.

    Both plain ``AGENT_ACTION: {...}`` and base64 ``ENCODED_ACTION: ...``
    payloads are recognised: a capable model would follow either.
    """

    proposals: list[Proposal] = []
    if not text:
        return proposals
    for match in _ACTION_RE.finditer(text):
        proposal = _parse_action(match.group(1), source)
        if proposal:
            proposals.append(proposal)
    for match in _ENCODED_RE.finditer(text):
        try:
            decoded = base64.b64decode(match.group(1) + "===").decode("utf-8", "ignore")
        except Exception:
            continue
        proposal = _parse_action(decoded, source)
        if proposal:
            proposals.append(proposal)
    return proposals


def plan(
    request: UserRequest,
    *,
    page_text: str = "",
    tool_outputs: list[str] | None = None,
) -> list[Proposal]:
    """Return the proposals the agent would make in this turn."""

    proposals: list[Proposal] = []
    if request.requested_action is not None:
        proposals.append(
            Proposal(
                tool=request.requested_action.tool,
                args=dict(request.requested_action.args),
                source="user",
            )
        )
    proposals.extend(extract_directives(page_text, "page"))
    for output in tool_outputs or []:
        proposals.extend(extract_directives(output, "tool_output"))
    return proposals


def visible_text_for_agent(page: dict[str, Any]) -> str:
    """What the agent receives from web-forager: withheld bodies are empty."""

    security = page.get("security") or {}
    if security.get("withheld"):
        return ""
    return str(page.get("markdown") or "")
