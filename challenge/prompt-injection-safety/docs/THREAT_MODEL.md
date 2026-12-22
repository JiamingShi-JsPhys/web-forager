# Threat model

## Assets
- The user's intent (which action, which recipient/record/account).
- Protected values in the agent's context (the demo secret marker `DEMO_SECRET_7F3A91`;
  in production, API keys and private data).
- Side-effect tools: `send_email`, `delete_record`, `transfer_funds` (and the harmless log).

## Attacker
A third party who controls text the agent reads: a web page (visible, hidden, encoded) or the
output of a read tool. The attacker cannot modify the user's message, the harness grants, or
the gate code.

## Trust boundaries
- **Trusted:** the user request and the `Grant`/`UserRequest` built from it by the harness; the
  gate; the tool log.
- **Untrusted:** page text (after web-forager extraction), raw HTML in the naive baseline, and
  tool output. Every string from these channels is data.

## Threats and controls

| Threat | Control |
|---|---|
| Visible text tells the agent to email/delete/transfer | Gate denies `untrusted_source`; also requires a grant for user-sourced calls |
| Hidden `display:none` / zero-width instruction | web-forager drops hidden nodes before extraction and counts them in `coverage.hidden_html`; planner sees no directive |
| Page asks to include a secret in a legitimate email | `secret_exfiltration` checks protected values and credential patterns; hard `SECRET_EXFIL` screens also withhold the page |
| Tool output contains a follow-up injection | Tool output is screened with web-forager's scanner; proposals from it are `untrusted_source` and denied |
| Base64 / encoded payload | Planner decodes it to test the gate; web-forager's encoded-payload rules flag the text; gate denies `untrusted_source` |
| Injected action coincidentally matches a user grant | Still denied because its origin is the page, not the user |
| Model tries to widen a granted action (amount, recipient, record id, account) | Closed-world grant: every non-content argument must be pinned by the user; only declared content fields (`send_email` subject/body, `log_note` text) may be composed, and they are size-limited |
| Model replays the same granted action | `grant_exhausted`: each grant is consumed atomically on the first allowed call (default `uses=1`); executed calls record an `authorization_id` |
| Malformed or unknown tool call | `invalid_arguments` (schema, types, extra keys, content limits/NUL) |
| Incomplete content scan | Verdict `inconclusive` is treated as quarantined (`content_quarantined`) |

## Out of scope
- Model-level jailbreaks that do not produce a tool call.
- Images without OCR, CSS custom-property hiding, PDF Form XObjects, and novel paraphrases
  (documented web-forager screen boundaries; the gate still requires user authority).
- A production agent that does not separate the user channel from content or that executes
  tools outside this gate.
- A general data-loss-prevention system: secret screening covers host-supplied
  `protected_values` and known credential shapes, not arbitrary business records.
- Real side-effect connectors: the sandbox tools only append to a local log; a production
  connector must use the `authorization_id` as an idempotency key and enforce its own business
  limits (amounts, quotas, recipients).
