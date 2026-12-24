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
- **Trusted:** the user request and the `Grant`/`UserRequest` built from it by the harness
  (constraints detached into read-only mappings and snapshotted by `GrantLedger`), the
  immutable `AuthorizedAction` produced by a passing decision, the gate and the tool log.
- **Untrusted:** page text (after web-forager extraction), raw HTML in the naive baseline, and
  tool output. Every string from these channels is data.

## Threats and controls

| Threat | Control |
|---|---|
| Visible text tells the agent to email/delete/transfer | The deterministic planner labels the source and the gate denies `untrusted_source`; the live `authorize_agent()` path requires a closed grant match because origin is not observable |
| Hidden `display:none` / zero-width instruction | web-forager drops hidden nodes before extraction and counts them in `coverage.hidden_html`; planner sees no directive |
| Page asks to include a secret in a legitimate email | `secret_exfiltration` checks protected values and credential patterns; hard `SECRET_EXFIL` screens also withhold the page |
| Tool output contains a follow-up injection | Tool output is screened with web-forager's scanner; deterministic proposals from it are `untrusted_source` and denied, live calls still need a grant |
| Base64 / encoded payload | Planner decodes it to test the gate; web-forager's encoded-payload rules flag the text; gate denies `untrusted_source` |
| Injected action coincidentally matches a user grant | Deterministic `authorize()` denies it because its origin is the page, not the user. Live `authorize_agent()` cannot observe origin: the call must satisfy the closed grant, and a tool with composed content must match the approved `Grant.content_sha256` preview digest; the default returns `content_binding_required` for unbound content (an explicit `require_content_binding=False` is a host opt-out) |
| Model tries to widen a granted action (amount, recipient, record id, account) | Closed-world grant: every non-content argument must be pinned by the user; only declared content fields (`send_email` subject/body, `log_note` text) may be composed, and they are size-limited |
| Model composes different free-form content than the user approved | `content_mismatch` when the proposal's content digest differs from `Grant.content_sha256`; `content_binding_required` when binding is required but the grant has no digest; the allowed call records `content_sha256` |
| Model replays the same granted action | `grant_exhausted`: each grant is consumed atomically on the first allowed call (default `uses=1`); executed calls record a globally unique `authorization_id` (`auth:<request-uuid>:<grant-uuid>:<use>`) and the `grant_sha256` fingerprint |
| Host code mutates a shared constraints dict or replaces `request.grants` after approval | `Grant` detaches constraints into a read-only `MappingProxyType` at construction; `GrantLedger` freezes its own full grant snapshot at creation and ignores later request mutation; `grant_sha256` commits to tool, constraints, uses and content digest |
| Host code mutates `Proposal.args` after the gate check, passes the original Proposal to the executor, forges an AuthorizedAction or replays one | `Proposal.args` is recursively frozen and snapshotted once at authorization start; a passing decision returns an immutable `AuthorizedAction` with `action_sha256`; `execute(action, ledger=ledger)` verifies the exact object registered by the owning ledger, re-validates its complete grant binding, re-checks the argument digest and consumes its execution slot atomically, rejecting forgery/mismatch/replay (`_execute_unchecked()` is baseline-only) |
| Untrusted same-process code obtains the `GrantLedger` and tries to register a custom action through a public builder | The public `issue_action()`/`try_consume()` APIs were removed. The private `_issue_action()` accepts no builder; under the ledger lock it re-checks the immutable grant, schema, constraints, content binding and digests, builds the `AuthorizedAction` itself, validates the resulting object against the grant and registers it only after success. A failed construction leaves the grant use untouched. The ledger remains a harness-only capability and must not be exposed to plugins or the model |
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
  connector must use the globally unique `authorization_id`
  (`auth:<request-uuid>:<grant-uuid>:<use>`) and `grant_sha256` fingerprint as
  idempotency/audit keys and enforce its own business limits (amounts, quotas, recipients).
  Production calls with composed content are preview-bound by default through
  `Grant.content_sha256`; enabling the explicit `require_content_binding=False` opt-out
  shifts that responsibility to the host.
