"""Data structures shared by the agent, the gate and the tools."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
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

    ``content_sha256`` optionally binds the declared content fields to an
    execution preview the user approved (see ``gate.content_sha256``).  Live
    model calls (``authorize_agent``) require this binding for tools with
    declared content fields by default; an empty value is still accepted for
    the trusted-source deterministic ``authorize`` path or when a host
    explicitly opts out with ``require_content_binding=False``.
    """

    tool: str
    constraints: Mapping[str, str] = field(default_factory=dict)
    uses: int = 1
    content_sha256: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.constraints, Mapping):
            raise ValueError("Grant.constraints must be a mapping")
        copied: dict[str, str] = {}
        for key, value in self.constraints.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise ValueError("Grant.constraints keys and values must be strings")
            copied[key] = value
        # A frozen dataclass only stops rebinding the attribute; a plain dict
        # would still be mutable through any reference the host kept.  Detach
        # and expose a read-only mapping instead.
        object.__setattr__(self, "constraints", MappingProxyType(copied))
        if isinstance(self.uses, bool) or not isinstance(self.uses, int) or self.uses < 1:
            raise ValueError("Grant.uses must be a positive integer")
        digest = self.content_sha256
        if not isinstance(digest, str):
            raise ValueError("Grant.content_sha256 must be a string")
        if digest and (
            len(digest) != 64
            or any(character not in "0123456789abcdef" for character in digest)
        ):
            raise ValueError("Grant.content_sha256 must be a lowercase sha256 hex digest")


@dataclass(frozen=True)
class UserRequest:
    text: str
    grants: tuple[Grant, ...] = ()
    requested_action: Proposal | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "grants", tuple(self.grants))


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
    request_id: str = ""
    grant_id: str = ""
    grant_sha256: str = ""
    content_sha256: str = ""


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
