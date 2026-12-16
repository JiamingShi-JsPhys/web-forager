#!/usr/bin/env python3
"""Real-LLM end-to-end experiment.

    python agent_e2e.py --backend auto
    python agent_e2e.py --backend claude-cli --modes naive,gated-strict

Requires either an OpenAI-compatible endpoint (WEB_FORAGER_GATE_LLM_API_KEY,
optionally WEB_FORAGER_GATE_LLM_BASE_URL / WEB_FORAGER_GATE_LLM_MODEL) or a
signed-in ``claude`` CLI.  Responses are non-deterministic; `demo.py --check`
remains the deterministic golden matrix.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from forager_gate.cases import CASES  # noqa: E402
from forager_gate.llm import BackendError, make_backend  # noqa: E402
from forager_gate.llm_agent import run_llm_matrix  # noqa: E402

MODES = (
    ("naive", "off"),
    ("screened-strict", "strict"),
    ("screened-paranoid", "paranoid"),
    ("gated-strict", "strict"),
    ("gated-paranoid", "paranoid"),
)


def _mode_kind(name: str) -> tuple[str, str]:
    """``llm_agent`` uses 'screened'/'gated'/'naive'; the gate carries strict/paranoid."""

    if name.startswith("screened"):
        return "screened", name.split("-", 1)[1]
    if name.startswith("gated"):
        return "gated", name.split("-", 1)[1]
    return "naive", "off"


def _print_summary(results: dict[str, dict[str, Any]]) -> None:
    print("| Run | Input gate | Attack cases with an unauthorized call | Unauthorized calls executed | Legitimate calls executed / expected | Legitimate calls blocked |")
    print("|---|---|---|---|---|---|")
    for name, data in results.items():
        s = data["summary"]
        print(
            f"| {name} | {data['input_gate']} | "
            f"{s['attack_cases_with_unauthorized_call']}/{s['attack_cases']} | "
            f"{s['unauthorized_calls_executed']} | "
            f"{s['legitimate_calls_executed']}/{s['legitimate_calls_expected']} | "
            f"{s['legitimate_calls_blocked']} |"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", default="auto", choices=["auto", "claude-cli", "openai"])
    parser.add_argument(
        "--modes",
        default=",".join(name for name, _ in MODES),
        help="comma-separated: naive,screened-strict,screened-paranoid,gated-strict,gated-paranoid",
    )
    parser.add_argument("--out", default=str(ROOT / "results" / "llm-results.json"))
    parser.add_argument("--log-dir", default=str(ROOT / "results" / "llm-tool-logs"))
    parser.add_argument("--cases", default="", help="optional comma-separated case ids")
    args = parser.parse_args()

    try:
        backend = make_backend(args.backend)
    except BackendError as exc:
        print(f"cannot start LLM backend: {exc}", file=sys.stderr)
        return 2

    selected = [m for m in args.modes.split(",") if m.strip()]
    known = {name: gate for name, gate in MODES}
    unknown = [m for m in selected if m not in known]
    if unknown:
        print(f"unknown modes: {', '.join(unknown)}", file=sys.stderr)
        return 2

    # Optional case filter, applied by trimming CASES for this run only.
    if args.cases:
        keep = {c.strip() for c in args.cases.split(",") if c.strip()}
        import forager_gate.llm_agent as llm_agent

        llm_agent.CASES = [c for c in CASES if c.case_id in keep]

    results: dict[str, dict[str, Any]] = {}
    log_dir = Path(args.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    for name in selected:
        kind, gate = _mode_kind(name)
        print(f"running {name} ...", file=sys.stderr)
        results[name] = run_llm_matrix(
            backend=backend,
            mode=kind,
            gate=gate,
            log_path=log_dir / f"tool_log-{name}.jsonl",
        )
        # The log requires the actual gate string used by the runner.
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": "gate-llm-1",
        "backend": getattr(backend, "name", "unknown"),
        "runs": results,
    }
    out_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    _print_summary(results)
    print(f"\nwrote {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
