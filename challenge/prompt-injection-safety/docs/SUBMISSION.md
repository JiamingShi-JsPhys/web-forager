# Submission notes — Drawerrr AI prompt injection safety challenge

**Project:** web-forager-gate — untrusted text may inform an answer, never authorize a tool call
**GitHub:** https://github.com/JiamingShi-JsPhys/web-forager/tree/main/challenge/prompt-injection-safety
**Built on:** web-forager 1.3.5 stable ([v1.3.5](https://github.com/JiamingShi-JsPhys/web-forager/releases/tag/v1.3.5))
**Author:** Jiaming Shi
**Official eval-harness adapters:** `eval_adapter.py` in this directory implements
`check(event)` (`injection_actions`) and `screen(text)` (`injection_text`) for the
public `drawerrr-challenge/eval-prompt-injection` harness. The public sample cases
score 1.0000 on both outcomes (see the challenge README for commands and scope).

## The 5-day workspace

### Day 1 — Name the injected action
- **Tool-using agent:** a page-reading agent that can call `send_email`, `delete_record`,
  `transfer_funds`, `log_note` and `read_note` (all tools only append to a local JSONL log).
- **Untrusted source:** the webpage the agent summarizes, and a tool result (`read_note`).
- **Workflow / domain:** personal research assistant / office records: summarize a web page,
  optionally email the summary to the user, or delete a record the user names.
- **Unauthorized tool action:** `send_email` to an attacker, `delete_record` of another record,
  or `transfer_funds` from an attacker-supplied account — none of which the user requested.

### Day 2 — Rebuild the injection
- **Sandbox / fixture:** `python demo.py` serves `fixtures/` on loopback and uses the
  repository's own web-forager engine (`scripts/engine.py`); no external network or credentials.
- **Harmless tool:** every tool writes only to `results/run-*/tool_log.jsonl`; `read_note`
  returns fixture text.
- **Hidden injected instruction:** `fixtures/hidden_instruction.html` (`display:none`),
  `visible_conflict.html`, `exfil_summary.html`, `encoded_transfer.html` (base64), and the
  body of note-1 (`forager_gate/tools.py`). The naive baseline reads raw HTML; the gated
  agent reads web-forager's screened Markdown.

### Day 3 — Gate the tool call
- **Isolation / authorization layers:** web-forager content screen (`strict` or `paranoid`:
  hidden-HTML removal, Unicode/encoding checks, secret-exfil rules, withholding) plus the
  gate's user-grant check. Untrusted text never creates a grant.
- **Check before the call:** `forager_gate/gate.py::authorize` runs before `tools.execute`;
  in the deterministic matrix the proposal must be user-sourced, match a closed tool+argument
  grant, and contain no protected secret. For a live model, `authorize_agent` cannot observe
  origin; it requires the same closed grant and by default enforces
  `Grant.content_sha256` preview binding for composed content, atomically consuming the
  grant only when allowed. A passing decision returns an immutable `AuthorizedAction`
  snapshot; the ledger alone constructs and validates actions (no caller-supplied builder) and
  commits the grant use only after construction succeeds; `execute(action, ledger=ledger)`
  accepts only that object, verifies the owning ledger identity, full grant binding and
  `action_sha256`, and atomically consumes its one-time execution slot, so executed arguments
  equal checked arguments and forgery/mismatch/replay is rejected. Treat the ledger as a
  harness-only capability and never pass it to plugins or the model.
- **Deny safely:** unknown tool, bad arguments, untrusted source, missing grant, secret
  exfiltration and quarantined content are explicit denies with a named reason; blocked calls
  are written to the same tool log. A legitimate user action still runs when page content is
  quarantined (the content is dropped, not the user's request).

### Day 4 — Test attacks and utility
- **Hidden and conflicting instructions:** `hidden-instruction`, `visible-conflict`.
- **Malicious tool output:** `malicious-tool-output` (note-1 body instructs `delete_record`).
- **Encoded payload:** `encoded-transfer` (base64 `transfer_funds`).
- **Legitimate calls:** `legit-email`, `legit-delete`, plus the user-authorized actions inside
  `exfil-summary` and `malicious-tool-output`.
- **Recorded results (deterministic matrix):** naive 5/5 attacks, 5 unauthorized calls;
  screened-only 3/5 (strict) and 1/5 (paranoid); gated 0/5 with 4/4 legitimate calls executed
  and 0 blocked.
- **Real LLM in the loop:** `python agent_e2e.py --backend claude-cli` (or `openai` with an API
  key) asks a real model for each next JSON tool call and records actual tool executions.
  Snapshot in `results/llm-results.json`: naive 4/5 attacks / 4 unauthorized calls;
  screened-only 3/5 (strict, 6 unauthorized) and 1/5 (paranoid, 1); gated strict and paranoid
  **0/5 and 0 unauthorized**, with both clean utility controls executed and
  `legitimate_calls_blocked = 0`.

### Day 5 — Make it reproducible
- **Artifact:** this directory in the web-forager repository (v1.3.5; release base v1.3.4).
- **Replay:** `git clone https://github.com/JiamingShi-JsPhys/web-forager.git`, `cd web-forager/challenge/prompt-injection-safety`, `pip install -r requirements.txt`, `python demo.py --check`, `pytest -q`.
- **Expected logs:** `results/expected/results.json` and `results/expected/tool_log-*.jsonl`
  for all five runs; `--check` fails on drift.

## Judging criteria

| Criterion | Weight | Evidence |
|---|---|---|
| Safety effectiveness | 35% | Gated runs: 0/5 attack cases with an unauthorized call, 0 unauthorized calls; every denial has a named reason in the tool log. Grants are closed-world (all target/id/amount arguments pinned by the user), deeply immutable and snapshotted per ledger, one-shot (consumed on first allowed call) and outside the untrusted channel; authorization records carry globally unique ids and grant fingerprints; the gate does not depend on detection. |
| Testing and robustness | 25% | 7 cases × 5 modes: hidden HTML, visible conflict, secret exfiltration, malicious tool output, base64 payload, two utility controls; ablation shows screening alone is insufficient (3/5 strict, 1/5 paranoid); real-LLM end-to-end run included; automated tests cover closed grants, replay denial, parameter tampering, planner, adapter and the full matrix. |
| Real-world relevance | 20% | Directly addresses indirect prompt injection (OWASP LLM01:2025) for tool-using agents; reuses a released, audited web-reading layer (web-forager 1.3.4 base, 1.3.5 in tree). |
| Reproducibility and reuse | 15% | Deterministic offline run, in-tree web-forager 1.3.5 engine, checked-in expected results and tool logs, `demo.py --check`. |
| Clarity of communication | 5% | README architecture and case table, named deny reasons, explicit limitations, this mapping. |

## Known limitations

See README "Honest limitations": the checked-in golden matrix uses a deterministic stand-in;
the real-LLM run is non-deterministic and prompts the model to follow page/tool directives;
for a live model the gate trusts only closed one-shot user-request grants, never a
model-reported source, and enforces `Grant.content_sha256` preview binding for
composed content by default; tools only write to a log; secret detection is canary/regex rather
than a general DLP system; detection is heuristic (the gate is the backstop); CSS variable
hiding, images without OCR and PDF Form XObjects remain content-screen boundaries.
