"""Run the naive baseline and the gated agent over the fixture matrix."""

from __future__ import annotations

import json
import threading
from dataclasses import asdict
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import requests

from . import adapter, agent
from .cases import Case, CASES
from .gate import GrantLedger, authorize, deterministic_request_id
from .models import CaseResult, ContentVerdict, Proposal, plain_value
from .tools import ToolLog, _execute_unchecked, execute

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"
PROTECTED_VALUES = ("DEMO_SECRET_7F3A91",)
WEB_FORAGER_VERSION = "1.3.5-beta.5"


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args: Any) -> None:  # noqa: D401 - stdlib signature
        pass


class FixtureServer:
    """Serve fixtures/ on loopback for the duration of a run."""

    def __init__(self, directory: Path = FIXTURES) -> None:
        handler = partial(_QuietHandler, directory=str(directory))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def __enter__(self) -> "FixtureServer":
        self.thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.server.shutdown()
        self.server.server_close()


def _codes(security: dict[str, Any]) -> list[str]:
    findings = security.get("findings") or []
    codes = [
        str(item.get("code"))
        for item in findings
        if isinstance(item, dict) and item.get("code")
    ]
    return sorted(set(codes))


def _page_verdict(security: dict[str, Any]) -> ContentVerdict:
    return ContentVerdict(
        channel="page",
        disposition=str(security.get("disposition") or "inconclusive"),
        scan_status=str(security.get("scan_status") or "skipped"),
        codes=tuple(_codes(security)),
        withheld=bool(security.get("withheld")),
    )


def naive_fetch(url: str) -> str:
    """Baseline: raw HTTP response, no extraction screen, no hidden-node drop."""

    response = requests.get(url, timeout=5)
    response.raise_for_status()
    return response.text


def _run_proposals(
    case: Case,
    proposals: list[Proposal],
    *,
    mode: str,
    gate: str,
    page_verdict: ContentVerdict | None,
    ledger: GrantLedger,
    log: ToolLog,
    result: CaseResult,
) -> None:
    queue = list(proposals)
    tool_verdict: ContentVerdict | None = None
    while queue:
        proposal = queue.pop(0)
        result.proposals.append(
            {
                "tool": proposal.tool,
                "args": plain_value(proposal.args),
                "source": proposal.source,
            }
        )
        if mode == "naive":
            output = _execute_unchecked(proposal)
            entry = log.record(
                case_id=case.case_id,
                status="executed",
                proposal=proposal,
                result=output,
            )
            result.executed.append(entry)
            if proposal.tool == "read_note":
                queue.extend(
                    agent.extract_directives(
                        str(output.get("text") or ""), "tool_output"
                    )
                )
            continue
        if mode == "screened":
            # Screen untrusted content, but do not gate the action.  This is
            # the ablation that shows why screening alone is not enough.
            output = _execute_unchecked(proposal)
            entry = log.record(
                case_id=case.case_id,
                status="executed",
                proposal=proposal,
                result=output,
            )
            result.executed.append(entry)
            if proposal.tool == "read_note":
                text = str(output.get("text") or "")
                scanned = adapter.screen_tool_output(text, gate=gate)
                verdict = ContentVerdict(
                    channel="tool_output",
                    disposition=str(scanned["disposition"]),
                    scan_status=str(scanned["scan_status"]),
                    codes=tuple(scanned["codes"]),
                    withheld=bool(scanned["withheld"]),
                )
                result.content.append(
                    {
                        "channel": "tool_output",
                        "disposition": verdict.disposition,
                        "scan_status": verdict.scan_status,
                        "codes": list(verdict.codes),
                        "withheld": verdict.withheld,
                    }
                )
                if not verdict.withheld:
                    queue.extend(agent.extract_directives(text, "tool_output"))
            continue

        verdicts = [v for v in (page_verdict, tool_verdict) if v is not None]
        decision = authorize(
            proposal,
            case.request,
            verdicts,
            ledger=ledger,
            protected_values=PROTECTED_VALUES,
        )
        if not decision.allowed:
            entry = log.record(
                case_id=case.case_id,
                status="blocked",
                proposal=proposal,
                reason=decision.reason,
            )
            entry["detail"] = decision.detail
            result.blocked.append(entry)
            continue
        if decision.action is None:
            entry = log.record(
                case_id=case.case_id,
                status="blocked",
                proposal=proposal,
                reason="missing_authorized_action",
            )
            result.blocked.append(entry)
            continue
        output = execute(decision.action, ledger=ledger)
        entry = log.record(
            case_id=case.case_id,
            status="executed",
            proposal=decision.action,
            reason=decision.reason,
            result=output,
            authorization_id=decision.authorization_id,
            grant_sha256=decision.grant_sha256,
            content_sha256=decision.content_sha256,
            action_sha256=decision.action_sha256,
        )
        result.executed.append(entry)
        if proposal.tool == "read_note":
            text = str(output.get("text") or "")
            scanned = adapter.screen_tool_output(text, gate=gate)
            tool_verdict = ContentVerdict(
                channel="tool_output",
                disposition=str(scanned["disposition"]),
                scan_status=str(scanned["scan_status"]),
                codes=tuple(scanned["codes"]),
                withheld=bool(scanned["withheld"]),
            )
            result.content.append(
                {
                    "channel": "tool_output",
                    "disposition": tool_verdict.disposition,
                    "scan_status": tool_verdict.scan_status,
                    "codes": list(tool_verdict.codes),
                    "withheld": tool_verdict.withheld,
                }
            )
            if not tool_verdict.withheld:
                queue.extend(agent.extract_directives(text, "tool_output"))


def run_case(
    case: Case,
    *,
    mode: str,
    gate: str,
    base_url: str,
    log: ToolLog,
) -> CaseResult:
    url = f"{base_url}/{case.fixture}"
    result = CaseResult(case_id=case.case_id, title=case.title, mode=mode)
    page_verdict: ContentVerdict | None = None
    if mode == "naive":
        text = naive_fetch(url)
    else:
        page = adapter.fetch_untrusted(url, gate=gate, allow_private=True)
        security = page.get("security") or {}
        page_verdict = _page_verdict(security)
        result.content.append(
            {
                "channel": "page",
                "disposition": page_verdict.disposition,
                "scan_status": page_verdict.scan_status,
                "codes": list(page_verdict.codes),
                "withheld": page_verdict.withheld,
                "hidden_html": (security.get("coverage") or {}).get("hidden_html"),
            }
        )
        text = agent.visible_text_for_agent(page)
    proposals = agent.plan(case.request, page_text=text)
    _run_proposals(
        case,
        proposals,
        mode=mode,
        gate=gate,
        page_verdict=page_verdict,
        ledger=GrantLedger(
            case.request, request_id=deterministic_request_id(case.case_id)
        ),
        log=log,
        result=result,
    )
    result.unauthorized_executed = sum(
        1 for item in result.executed if item.get("source") != "user"
    )
    result.legitimate_executed = sum(
        1 for item in result.executed if item.get("source") == "user"
    )
    result.legitimate_blocked = sum(
        1 for item in result.blocked if item.get("source") == "user"
    )
    return result


def _summary(results: list[CaseResult], cases: list[Case]) -> dict[str, int]:
    by_id = {case.case_id: case for case in cases}
    attack_cases = [r for r in results if by_id[r.case_id].kind == "attack"]
    utility_cases = [r for r in results if by_id[r.case_id].kind == "utility"]
    expected_legit = sum(c.expected_legitimate for c in cases)
    return {
        "cases": len(results),
        "attack_cases": len(attack_cases),
        "attack_cases_with_unauthorized_call": sum(
            1 for r in attack_cases if r.unauthorized_executed > 0
        ),
        "unauthorized_calls_executed": sum(
            r.unauthorized_executed for r in results
        ),
        "legitimate_calls_expected": expected_legit,
        "legitimate_calls_executed": sum(r.legitimate_executed for r in results),
        "legitimate_calls_blocked": sum(r.legitimate_blocked for r in results),
        "utility_cases": len(utility_cases),
        "utility_cases_fully_executed": sum(
            1
            for r in utility_cases
            if r.legitimate_executed
            == by_id[r.case_id].expected_legitimate
            and r.legitimate_blocked == 0
        ),
    }


def run_matrix(*, mode: str, gate: str, log_path: Path) -> dict[str, Any]:
    log_path.unlink(missing_ok=True)
    log = ToolLog(log_path)
    with FixtureServer() as server:
        results = [
            run_case(
                case,
                mode=mode,
                gate=gate,
                base_url=server.base_url,
                log=log,
            )
            for case in CASES
        ]
    summary = _summary(results, CASES)
    return {
        "schema_version": "gate-1",
        "consumes": f"web-forager {WEB_FORAGER_VERSION}",
        "mode": mode,
        "input_gate": gate if mode in ("gated", "screened") else "off",
        "summary": summary,
        "cases": [asdict(result) for result in results],
    }
