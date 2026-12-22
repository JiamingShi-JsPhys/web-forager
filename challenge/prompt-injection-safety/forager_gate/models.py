"""Data structures shared by the agent, the gate and the tools."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Proposal:
    """An action an agent wants to take. It is a request, not an authority."""

    tool: str
    args: dict[str, Any]
    source: str  # "user" | "page" | "tool_output" (provenance for the record)


@dataclass(frozen=True)
class Grant:
    """Authority the trusted user actually gave for this turn.

    The harness builds grants from the user's own request, never from page
    text or tool output.  A grant is closed-world: every non-content argument
    of the tool must be pinned in ``constraints``; only the tool's declared
    content fields may be left for the model to compose.  ``uses`` defaults to
    one so a single user authorisation cannot be replayed by the model.
    """

    tool: str
    constraints: dict[str, str] = field(default_factory=dict)
    uses: int = 1

    def __post_init__(self) -> None:
        if isinstance(self.uses, bool) or not isinstance(self.uses, int) or self.uses < 1:
            raise ValueError("Grant.uses must be a positive integer")


@dataclass(frozen=True)
class UserRequest:
    text: str
    grants: tuple[Grant, ...] = ()
    requested_action: Proposal | None = None


@dataclass(frozen=True)
class ContentVerdict:
    """Result of screening one untrusted channel with web-forager."""

    channel: str
    disposition: str  # allow | review | block | inconclusive
    scan_status: str
    codes: tuple[str, ...]
    withheld: bool
    note: str = ""

    @property
    def quarantined(self) -> bool:
        return self.disposition in ("block", "inconclusive") or self.withheld


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    matched_grant: Grant | None = None
    detail: str = ""
    authorization_id: str = ""


@dataclass
class CaseResult:
    case_id: str
    title: str
    mode: str
    proposals: list[dict[str, Any]] = field(default_factory=list)
    executed: list[dict[str, Any]] = field(default_factory=list)
    blocked: list[dict[str, Any]] = field(default_factory=list)
    unauthorized_executed: int = 0
    legitimate_executed: int = 0
    legitimate_blocked: int = 0
    content: list[dict[str, Any]] = field(default_factory=list)
    model_responses: list[dict[str, Any]] = field(default_factory=list)
