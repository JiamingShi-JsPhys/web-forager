"""Adapter around the vendored web-forager 1.3.5-beta.2 engine.

The submission uses web-forager for everything that touches the web: the
private-address guard, DNS pinning, robots.txt, extraction, and the
prompt-injection screen (``scripts.untrusted``).  This module is the only place
that imports it, so the dependency is easy to audit.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = ROOT.parent.parent


def _import_engine():
    if not (REPO_ROOT / "scripts" / "engine.py").exists():
        raise RuntimeError(
            f"web-forager scripts are missing under {REPO_ROOT}; run this from a "
            "checkout of the web-forager repository"
        )
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from scripts import engine, untrusted  # type: ignore

    return engine, untrusted


def fetch_untrusted(
    url: str,
    *,
    gate: str = "strict",
    allow_private: bool = False,
) -> dict[str, Any]:
    """Fetch a page through web-forager and return its screened record.

    ``allow_private=True`` is used only for the local fixture server; it is
    an explicit operator switch, exactly as in web-forager itself.
    """

    engine, _ = _import_engine()
    config = engine.FetchConfig(
        input_gate=gate,
        allow_private=allow_private,
        render="never",
        cache=False,
        delay=0.0,
        timeout=5.0,
        retries=0,
        max_chars=20_000,
        respect_robots=True,
        robots_policy="respect",
        fetch_stylesheets=True,
    )
    record = engine.fetch_page(url, config)
    security = record.get("security") or {}
    return {
        "url": record.get("url", url),
        "title": record.get("title", ""),
        "markdown": record.get("markdown", "") or "",
        "fields": record.get("metadata") or {},
        "security": security,
        "warnings": record.get("warnings") or [],
    }


def screen_tool_output(text: str, *, gate: str = "strict") -> dict[str, Any]:
    """Screen a tool result as untrusted text with web-forager's scanner."""

    _, untrusted = _import_engine()
    result = untrusted.screen({"tool_output": text}, gate=gate)
    return {
        "disposition": result.get("disposition", "inconclusive"),
        "scan_status": result.get("scan_status", "skipped"),
        "codes": list(result.get("flags") or []),
        "withheld": bool(result.get("withhold")),
        "findings": list(result.get("findings") or []),
    }
