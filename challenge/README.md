# Challenge modules

## Prompt-injection safety challenge (`forager_gate`)

The Drawerrr AI prompt injection safety challenge submission lives in
[`prompt-injection-safety/`](prompt-injection-safety/README.md). It is a
self-contained, offline demonstration of a fail-closed authorization gate
between untrusted web/content and agent tool calls, built on web-forager's
engine and prompt-injection screen.

Quick links:

- [Challenge README, threat model and results](prompt-injection-safety/README.md)
- [Submission mapping (5-day plan + judging criteria)](prompt-injection-safety/docs/SUBMISSION.md)
- [Threat model](prompt-injection-safety/docs/THREAT_MODEL.md)
- [Official eval-harness adapters](prompt-injection-safety/eval_adapter.py)
  (`check(event)` for `injection_actions`, `screen(text)` for `injection_text`)

Reproduce the deterministic matrix from this directory:

```bash
cd prompt-injection-safety
pip install -r requirements.txt
python demo.py --check
pytest -q
```

The official public eval-harness sample cases can be run against
`eval_adapter.py`; see the [challenge README](prompt-injection-safety/README.md#official-eval-harness-adapters)
for commands and measured public-sample scores.
