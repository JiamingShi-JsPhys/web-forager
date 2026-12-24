# Security audit — 1.3.5

**Date:** 2026-12-24
**Baseline:** the `1.3.5` tree (carrying the `1.3.4` stable-release
review — delivery completeness, CSS/PDF coverage, DNS guard, error and
session paths), the `1.3.5-beta` follow-up (closed one-shot authorization
grant, streaming browser route limit, strict-isolation proxy policy,
whole-tree Windows profile audit and the prompt-injection challenge gate),
the `1.3.5-beta.2` follow-up (one shared browser egress policy, method/upload
bounds, cookie continuity, preview-bound gate content, globally unique
authorization ids and real-Chromium route coverage), the `1.3.5-beta.3`
follow-up (strict/private conflict detection, fail-closed port parsing,
immutable authorization snapshots, resource/privacy regression tests and
visual-injection boundary samples), the `1.3.5-beta.4` follow-up: explicit
Python 6to4 blocking with cross-version CI, deeply immutable
Proposal/AuthorizedAction execution snapshots and DNS pool diagnostics, and
the `1.3.5-beta.5` ECC follow-up: ledger-bound AuthorizedAction execution
(forgery/replay rejection), one-shot proposal snapshotting, 128-bit IPv6
special-range parity (including `2001::/23`, `3fff::/20`, `4000::/3`) and
Python-render/proxy method/upload enforcement, and the `1.3.5-beta.6`
strict-audit follow-up: Browser `100:0:0:1::/64` Dummy IPv6 Prefix parity,
private ledger-controlled action issuance and transactional grant consumption.
**Scope:** every delivery path in the repository — HTTP fetch, the Python and
Node MCP servers, browser playbooks, PDF, DOCX, XLSX, EPUB, RSS/Atom, the
scholarly APIs and Bilibili — and the in-tree `challenge/prompt-injection-safety`
authorization gate.

This file records what changed, where it is implemented, which test pins it,
and which boundaries remain. It is not a claim that the screen catches every
attack; it is a map from a security promise to the code and the test that
support it.

## Fixed in this version

| Finding | Implementation | Pinned by |
|---|---|---|
| IANA `100:0:0:1::/64` (Dummy IPv6 Prefix, assigned 2025-04) was blocked on Python via `is_reserved` but not by Browser `netguard`; Python/Browser explicit tables had other version-dependent gaps (`64:ff9b:1::/48`, `::/128`) | Browser adds `inIpv6Prefix(ip, "100:0:0:1::", 64)`; Python `_BLOCKED_NETWORKS` adds `100:0:0:1::/64`, `64:ff9b:1::/48` and `::/128`; a versioned IANA fixture drives Python and Browser tests across `isBlockedIp`/`resolvePublicAddress`/`isPublicRequestUrl`/`assertPublicUrl` with public controls | `tests/test_netguard.py::test_iana_ipv6_special_registry_fixture_is_blocked`, `browser/tests/netguard.test.js::IANA IPv6 special registry fixture is blocked on every Browser path` |
| `GrantLedger.issue_action()` was a public registration API accepting a caller-supplied builder, so same-process code holding a ledger reference could register an action that did not match the immutable grant | Public `issue_action()` and `try_consume()` removed; private `_issue_action()` takes no builder and, under the lock, re-checks grant/schema/constraints/content binding, constructs `AuthorizedAction` and validates its full grant binding (`_action_problem`) before registering; `consume_execution()`/`execute()` re-validate the registered action against its grant; docs state the ledger is a harness-only capability | `challenge/prompt-injection-safety/tests/test_gate.py::test_ledger_has_no_public_builder_and_revalidates_grants_itself`, `::test_execute_revalidates_a_registered_action_against_its_grant` |
| Grants were consumed before action construction (beta.5 release note claimed the reverse); a builder failure or concurrent callers could lose/consume the last use | `_issue_action()` holds the ledger lock, builds and validates the full action before committing counters/registration; construction failure rolls back naturally; concurrency test with 8 threads and one use proves exactly one succeeds and seven get `grant_exhausted` | `challenge/prompt-injection-safety/tests/test_gate.py::test_failed_action_construction_does_not_consume_grant`, `::test_concurrent_authorization_consumes_the_last_grant_use_once` |
| `AuthorizedAction` could be forged with a self-consistent recomputed digest, replayed after one-shot authorization, and the public `execute_unchecked()` bypassed the gate; validation/snapshot race could rebind `proposal.args` | `GrantLedger` registers the exact issued action; `execute(action, ledger=ledger)` verifies the owning ledger identity, full grant binding and atomically records execution, rejecting forged/replayed actions; `execute_unchecked` is now baseline-only `_execute_unchecked`; `authorize*` snapshots `Proposal.args` once before validation and action construction commits the grant only after building the snapshot | `challenge/prompt-injection-safety/tests/test_gate.py::test_authorization_ids_are_globally_unique_across_requests_and_grants`, `::test_content_binding_requires_the_exact_preview_digest`, `challenge/prompt-injection-safety/tests/test_llm_agent.py::test_a_replayed_model_call_is_denied_by_the_one_shot_ledger` |
| IPv6 special-range parity gaps: Python lacked explicit `3fff::/20` and `4000::/3`; Browser regexes missed canonically compressed `2001::1` and lacked `3fff::/20` / `4000::/3` | Python explicit list adds `2001::/23`, `3fff::/20`, `4000::/3`; Browser `netguard` compares 128-bit prefixes via numeric expansion and blocks the same ranges plus NAT64 forms; tests cover canonical compression and public controls on both backends | `tests/test_netguard.py::test_special_ipv6_ranges_are_blocked_explicitly`, `browser/tests/netguard.test.js::IPv6 transition and special ranges are blocked` |
| Python render path and proxy HTTP forwarding allowed arbitrary methods and unbounded bodies, bypassing the browser GET/HEAD + 1 MiB policy | Python render route guard and `pinning-proxy.js` enforce the shared method allowlist (`WEB_FORAGER_BROWSER_ALLOW_METHODS`, default GET/HEAD) and `WEB_FORAGER_BROWSER_MAX_REQUEST_BYTES` (1 MiB default, declared and streaming checks; 405/413); invalid render config fails closed; tests cover helper/guard and proxy enforcement | `tests/test_render_policy.py`, `browser/tests/pinning-proxy.test.js::read-only proxy refuses disallowed methods and oversized uploads` |
| Python explicit IPv6 block list omitted 6to4 `2002::/16`, relying on `ipaddress.is_private` which differs on Python 3.10.14 vs 3.10.15 | `2002::/16` added to `_BLOCKED_NETWORKS` (independent of stdlib classification); tests assert explicit membership, `_blocked_ip`, URL refusal and IPv4-embedded 6to4 samples; CI runs Python 3.10.14 and 3.10.15 | `tests/test_netguard.py::test_6to4_addresses_are_blocked_explicitly`, `.github/workflows/ci.yml` |
| `Proposal.args` stayed mutable and the gate/executor shared the same Proposal object (authorization-to-execution TOCTOU) | `Proposal.args` is recursively frozen (`MappingProxyType`/tuples); decisions return an immutable `AuthorizedAction` with tool/args/ids/fingerprints and `action_sha256`; `execute(action, ledger=ledger)` requires the exact action registered by the issuing ledger and consumes its execution slot atomically (rejecting forged/replayed actions); `_execute_unchecked()` is baseline-only; runner/LLM agent execute `decision.action` and log `action_sha256` | `challenge/prompt-injection-safety/tests/test_gate.py::test_authorization_ids_are_globally_unique_across_requests_and_grants`, `challenge/prompt-injection-safety/tests/test_llm_agent.py::test_a_replayed_model_call_is_denied_by_the_one_shot_ledger` |
| DNS pool exhaustion lacked diagnostic counters/recovery evidence on both backends | Python exposes `_dns_pool_snapshot()` (`inflight`, `max_inflight`, `busy_rejected`, `timed_out`, `completed`) with saturation/recovery assertions; Browser limiter exposes `activeRejected`, `dnsRejected`, `dnsTimedOut` and repeated-timeout recovery tests | `tests/test_dns_pinning.py::test_dns_workers_are_bounded_and_fail_closed`, `browser/tests/network-limiter.test.js::repeated DNS timeouts keep the slot held and recover after resolution` |
| `WEB_FORAGER_STRICT_ISOLATION=1` combined with `WEB_FORAGER_ALLOW_PRIVATE` / `allow_private` still disabled private-address checks and DNS pinning | Python `FetchConfig.validate()`, `HttpFetcher`, `_public_addresses()`, `_scope_connection()` and `_start_render_proxy()` reject the conflict (including `--allow-private`); Browser `network-policy.js::assertNoStrictIsolationConflict()`/`allowPrivateEnabled()`/`parseAllowPrivate()` reject both env spellings (1/true/yes/on) and parse explicit option strings without `Boolean("false")` coercion; `netguard.resolveAllowPrivate()` fails closed for explicit `allowPrivate: true` under strict, and bridge/CLI/pinning-proxy CLI refuse startup | `tests/test_dns_pinning.py::test_strict_isolation_refuses_allow_private_from_env_and_option`, `::test_strict_isolation_refuses_allow_private_on_direct_paths`, `tests/test_netguard.py::test_cli_strict_isolation_refuses_allow_private`, `browser/tests/network-policy.test.js::strict isolation conflicts with allow-private on every spelling`, `browser/tests/netguard.test.js::boolean option strings are parsed, not coerced with Boolean()`, `::strict isolation rejects an allow-private opt-in in netguard`, `browser/tests/cli.test.js::--allow-private is refused under strict isolation`, `::--allow-private=false does not enable private access or conflict`, `browser/tests/pinning-proxy.test.js::strict isolation refuses allow-private in the proxy and its CLI`, `browser/tests/real-chromium.test.js::the real bridge fails closed on strict/private conflict and invalid ports` |
| A non-empty invalid port configuration silently fell back to 80/443 (and the render proxy CLI did the same) | `parsePortList()` accepts the default only for an empty value and returns null if any entry is invalid/empty/out-of-range; `browserAllowedPorts()` propagates null and bridge `start()`/`installNetGuard()` plus `route-fetch.js` reject it; `pinning-proxy-cli.js` uses the same parser while keeping explicit `any`/`*` | `browser/tests/network-policy.test.js::the target-port policy defaults to 80/443, extends, and rejects invalid entries`, `browser/tests/route-fetch.test.js::an invalid port policy or strict/private conflict fails closed`, `browser/tests/pinning-proxy.test.js::strict isolation refuses allow-private in the proxy and its CLI`, `browser/tests/real-chromium.test.js::the real bridge fails closed on strict/private conflict and invalid ports` |
| `Grant.constraints` was a mutable shared dict despite `frozen=True`, and `GrantLedger` read the mutable request live (TOCTOU) | `Grant.__post_init__` detaches a copy into `MappingProxyType` and validates string key/value pairs; `GrantLedger` freezes a full request/grant snapshot at creation; `grant_id` UUIDv5 commits to `grant_sha256` over tool + constraints + uses + `content_sha256`, which is logged with the authorization record | `challenge/prompt-injection-safety/tests/test_gate.py::test_grant_constraints_are_detached_read_only_and_fingerprinted`, `::test_ledger_freezes_the_grant_snapshot_against_later_request_mutation`, `challenge/prompt-injection-safety/tests/test_llm_agent.py::test_a_replayed_model_call_is_denied_by_the_one_shot_ledger` |
| A large upload could be buffered before the bridge checked its size; DNS sustained failures and cookie error logging lacked regression coverage; visual-injection boundaries lacked adversarial samples | Default GET/HEAD and 1 MiB cap remain; a real Chromium 1 MiB + 1 probe is rejected before the server; repeated DNS timeouts hold/release slots and recover; a real bridge error path asserts forwarded Cookie values never appear in stderr/JSON-RPC/results; new P3 tests pin CSS `color: var()` as a known boundary and assert `paranoid` fail-closed for cross-origin CSS, PDF Form XObjects and unavailable OCR | `browser/tests/real-chromium.test.js::the real bridge refuses an upload above the default 1 MiB cap`, `::the real bridge route fetch forwards cookies and follows redirects`, `browser/tests/network-limiter.test.js::repeated DNS timeouts keep the slot held and recover after resolution`, `tests/test_visual_injection_regressions.py` |
| Global `WEB_FORAGER_STRICT_ISOLATION=1` did not reach the browser bridge; the bridge checked only `WEB_FORAGER_BROWSER_STRICT_ISOLATION`, and `ALLOW_UNSAFE_CDP=1` could still attach | `browser/lib/network-policy.js::strictIsolation()` accepts either switch; strict mode is checked before `ALLOW_UNSAFE_CDP`, overrides `ALLOW_UNSAFE_PROFILE`/`ALLOW_UNRESTRICTED_PROFILE`, and audits new/reused profiles; docs and release wording corrected | `browser/tests/network-policy.test.js::global strict isolation applies to the browser and cannot be shadowed by browser flags`, `browser/tests/real-chromium.test.js::global strict isolation refuses CDP even with the unsafe opt-in set` |
| The new route fetch bypassed the proxy's target-port allowlist and active/DNS concurrency limits | `network-policy.js` defines the shared port allowlist (80/443 default, `WEB_FORAGER_BROWSER_ALLOWED_PORTS` extends), one limiter (64 active requests, 16 in-flight DNS lookups, same-hostname dedupe) and the bridge passes it to both `startPinningProxy` and `boundedRouteFetch`; the DNS cap now sits in the shared `netguard` resolution layer (with a process-wide default for pre-navigation/robots callers), and `route-fetch.js` checks the port before DNS and holds an active slot while waiting for DNS, connect, headers and the body; `WEB_FORAGER_BROWSER_MAX_ACTIVE`/`WEB_FORAGER_BROWSER_DNS_INFLIGHT` override the defaults and invalid values fail startup | `browser/tests/route-fetch.test.js::the target-port allowlist is enforced before any connection`, `::default policy refuses 8080 and 8443 before DNS or connect`, `::a shared limiter refuses an active request while a download is streaming`, `browser/tests/network-limiter.test.js`, `browser/tests/netguard.test.js::netguard resolutions use the shared DNS limiter and fail closed when full`, `browser/tests/real-chromium.test.js::the real bridge enforces the shared active request limit` |
| Routed browser requests forwarded any HTTP method and an unbounded body | Default method policy is GET/HEAD; `WEB_FORAGER_BROWSER_ALLOW_METHODS` opts into known methods; uploads are capped by `WEB_FORAGER_BROWSER_MAX_REQUEST_BYTES` (default 1 MiB), with GET/HEAD never copied, declared `Content-Length` checked first when Playwright exposes it, the returned Buffer reused and the remaining browser-to-bridge copy documented as unavoidable in Playwright's route API; invalid settings fail bridge startup | `browser/tests/route-fetch.test.js::POST method and body are forwarded only when explicitly allowed`, `::an upload above the request-body limit is refused before contact`, `browser/tests/route-limit.test.js`, `browser/tests/real-chromium.test.js::the real bridge enforces the target-port allowlist and method/upload caps` |
| The route used `request.headers()`, which omits `Cookie`, breaking signed-in profiles; simply reading `allHeaders()` would expose `Cookie` to the route Node layer without a policy | `WEB_FORAGER_BROWSER_COOKIE_POLICY=forward` (default) takes complete headers via `request.allHeaders()` (including `Cookie`) and preserves `Set-Cookie`; `strip` uses `request.headers()` without `Cookie` and drops `Set-Cookie` before fulfill; the bridge holds forwarded headers transiently and never logs them; invalid policy fails startup; a real Chromium test sets a cookie and sees it on a routed subresource | `browser/tests/network-policy.test.js::the cookie forwarding policy is explicit and fails closed on invalid values`, `browser/tests/route-fetch.test.js::a small pinned response is returned with decoded bytes and headers`, `browser/tests/real-chromium.test.js::the real bridge route fetch forwards cookies and follows redirects` |
| The route JS budget ignored the `Buffer.concat` and `route.fulfill` copies, and was described as if it bounded browser RSS | `route-fetch.js` reserves chunks plus the contiguous concat copy before allocating; the bridge reserves one fulfillment copy while serializing and releases after `route.fulfill`; the shared budget is three times the per-response limit; docs state this is a JS retention budget, not Chromium RSS, and note Playwright's route API still buffers the request body before the bridge sees it | `browser/tests/route-fetch.test.js::concurrent responses share an in-flight byte budget including the concat copy`, `::the contiguous concat copy must fit in the budget before it is allocated` |
| Challenge gate docs claimed live model calls are denied whenever an injected action matches a grant, and free-form content had no preview binding | `Grant.content_sha256` pins the approved preview digest (`preview_proposal()` builds the visible preview); `authorize_agent()` defaults to `require_content_binding=True`, returning `content_mismatch` on drift and `content_binding_required` (without consuming the grant) for unbound live content; explicit `require_content_binding=False` is the host opt-out; allowed calls log `content_sha256`; README/THREAT_MODEL explain that live `authorize_agent()` cannot observe origin and relies on the closed grant | `challenge/prompt-injection-safety/tests/test_gate.py::test_content_binding_requires_the_exact_preview_digest`, `::test_content_binding_is_required_by_default_for_live_model_content`, `challenge/prompt-injection-safety/tests/test_llm_agent.py::test_unbound_live_content_is_denied_by_default` |
| `authorization_id` (`auth-1`, …) was only unique inside one ledger | `GrantLedger` creates a request UUID and per-grant UUIDv5 ids; `authorization_id` is `auth:<request-uuid>:<grant-uuid>:<use>`; live ledgers use random UUIDs and the deterministic demo uses stable UUIDv5 ids per case; the log also records the content digest | `challenge/prompt-injection-safety/tests/test_gate.py::test_authorization_ids_are_globally_unique_across_requests_and_grants`, `::test_a_grant_is_consumed_once_and_replay_is_rejected` |
| The new route chain had no real-browser coverage for redirect statuses, method preservation or concurrency limits | The opt-in real-Chromium suite spawns the real bridge and verifies 301/302/303/307/308 redirects, POST preserved on 307/308, cookie continuity, target-port allowlisting, POST opt-in with the upload cap, the shared active-request limit, and strict-isolation precedence | `browser/tests/real-chromium.test.js::the real bridge route fetch follows redirect statuses and preserves POST on 307/308`, `::the real bridge route fetch forwards cookies and follows redirects`, `::the real bridge enforces the target-port allowlist and method/upload caps`, `::the real bridge enforces the shared active request limit` |
| Challenge gate grants only constrained listed arguments; an empty grant authorized the whole tool | Grants are closed-world: every non-content argument must be pinned in the grant; empty/partial/unknown-constraint grants return `invalid_grant`; only declared content fields (`send_email` subject/body, `log_note` text) may be model-composed, with length/NUL limits and secret screening | `challenge/prompt-injection-safety/tests/test_gate.py::test_grant_must_bind_every_non_content_argument`, `::test_a_grant_cannot_leave_a_transfer_amount_to_the_model`, `::test_content_fields_are_explicit_and_bounded` |
| Challenge gate grants could be replayed on every model step | `GrantLedger` consumes a grant atomically when allowed (default `uses=1`); a repeat returns `grant_exhausted`; every executed gated call records its `authorization_id`; untrusted/secret denials do not consume the grant | `challenge/prompt-injection-safety/tests/test_gate.py::test_a_grant_is_consumed_once_and_replay_is_rejected`, `::test_untrusted_denials_do_not_consume_the_grant`, `::test_explicit_multi_use_grant_runs_twice_then_exhausts`, `challenge/prompt-injection-safety/tests/test_llm_agent.py::test_a_replayed_model_call_is_denied_by_the_one_shot_ledger` |
| Feed, scholar, Bilibili and surf search results bypassed the injection screen | `scripts/delivery.py` screens every third-party string in an MCP payload at the server boundary (`mcp_server.handle_request`), and the CLI runs the same gateway before `--agent` output; a record wrapped by the engine's `delivery.Screened` marker (or the JS Symbol) is not decided twice, and only when its screening gate is at least as strict as the current one | `tests/test_delivery_gateway.py` (canary through `web_feed`, `web_scholar`, `web_bilibili`, `web_surf`, and `run.py --action feed`) |
| PDF `3 Tr` text reached the Markdown body | `scripts/pdf.py` tracks the text rendering mode (including `q`/`Q`), removes the invisible chunks from the page text and reports them as `invisible_text`; pypdf's font mapping and the content-stream decoder are both kept | `tests/test_pdf_invisible.py` |
| The browser `summary` and run warnings were not screened | `screenPayload()` in `browser/lib/untrusted.js`; `browser/run.js` screens `summary` plus the run-level warnings, adds `security.summary` and clears both on withhold. Record `url`, `final_url`, `warnings` and `interaction_trace` joined the screened fields | `browser/tests/untrusted.test.js` |
| XLSX hidden-column range could exhaust memory | `scripts/documents.py` clamps `min`/`max` to the columns the extractor reads and keeps the range symbolic instead of `range(min, max)` | `tests/test_hidden_sources.py::test_xlsx_hidden_column_range_is_not_expanded` |
| External CSS made hidden-node coverage claim `checked: true` | `untrusted.hidden_html()` now reports `checked: false` when an external stylesheet exists or a `<style>` selector cannot be parsed; `unparsed_selectors` is counted | `tests/test_hidden_sources.py` |
| DOCX style inheritance hid text from the extractor | `_DocxStyles` resolves `w:rStyle`, `w:basedOn` chains and `docDefaults` | `tests/test_hidden_sources.py` (character style, based-on, defaults) |
| A paranoid fail-closed decision was rewritten to `disposition: "block"` | `withheld_reason` (`hard_rule`, `signal`, `hidden_provenance`, `incomplete_scan`, `policy`) in Python and JS; the browser keeps the scan's own `disposition` beside `withheld: true` | `tests/test_isolation_hotfix.py`, `browser/tests/untrusted.test.js` |
| The withheld warning claimed a strict-mode hard hit under every gate | `untrusted.withheld(..., reason=, gate=)` and the JS equivalent name the real gate and reason | `tests/test_isolation_hotfix.py::test_paranoid_incomplete_engine_record_names_its_reason` |
| A withheld browser capture could come back through `browser_session` | `browser/run.js` removes the captures of withheld records before the session is saved and screens the session chain/visited; `browser/mcp_server.js` screens `captured`, `visited` and `chain` on every read | `browser/tests/session-security.test.js` (canary in a session file, read under `paranoid`) |
| A third-party `security` field suppressed the scan | Only `delivery.Screened` (Python class) and the module-private Symbol (JS) mark a record; a plain object with a forged `security` key is scanned, and a record screened at a weaker gate is re-decided | `tests/test_delivery_gateway.py`, `browser/tests/session-security.test.js` |
| Protocol-key exemption was applied at every depth | Exemption applies only at the payload root; a nested `status`, `count` or `query` is third-party text | `tests/test_delivery_gateway.py::test_protocol_key_exemption_is_root_only`, `browser/tests/session-security.test.js` |
| PDF Form XObject state was unaccounted for | `_form_xobjects()` counts forms per page; `invisible_coverage.form_xobjects > 0` forces `checked: false`, so the record is `inconclusive` and `paranoid` withholds it | `tests/test_pdf_invisible.py::test_form_xobject_makes_the_hidden_layer_incomplete` |
| Text inside a `security` subobject was exempt from the scan | The gateway no longer skips a key by the name `security`; only a sealed record is skipped. Third-party text under `security.*` and an old weaker-gate `findings[].snippet` are screened and cleared | `tests/test_delivery_gateway.py::test_text_inside_a_security_subobject_is_screened`, `::test_a_weaker_gate_record_clears_its_old_finding_snippets`; `browser/tests/session-security.test.js` |
| `browser_session` cleaned only the in-memory copy | `browser/mcp_server.js` calls `saveSession()` after a withholding scan, so the file the tool points at no longer keeps the raw title/URL | `browser/tests/session-security.test.js` (reads the session file from disk) |
| A delivered metadata field was never scanned (`published`, `modified`, `canonical_url`, …) | `metadata_text()` scans every metadata value; the page scan also covers `url`, `final_url`, `content_type` and `warnings` | `tests/test_delivery_gateway.py::test_metadata_published_is_screened` |
| Two fields could collide on one path and hide a value | The gateway keys the scan by an opaque id; paths are labels only and are sanitized before delivery | `tests/test_delivery_gateway.py::test_path_collisions_cannot_hide_a_field`, `browser/tests/session-security.test.js` |
| A JSON key could carry the payload | Nested keys are scanned; a matching key is renamed to `[withheld]` and removed from finding/coverage labels | `tests/test_delivery_gateway.py::test_a_json_key_is_screened`, `browser/tests/session-security.test.js` |
| A repeated bad key survived because findings are deduplicated | `untrusted.screen()` records `field_hits` before dedupe; the gateway renames every hit and every unchecked key, then scrubs any surviving copy | `tests/test_key_withholding.py`, `browser/tests/gateway-gaps.test.js` |
| Browser metadata used a whitelist | `recordTextFields` flattens every metadata value; `browser_run` screens the whole record with `screenPayload` before sealing | `browser/tests/gateway-gaps.test.js` |
| Browser errors bypassed the gate | `screenError()` in `run.js fail()`; the MCP bridge fallback returns a fixed `bridge_error` instead of stderr | `browser/tests/gateway-gaps.test.js` |
| CSS variables or escapes could hide text with `checked: true` | `unresolved_declarations` on visibility-relevant properties keeps the layer incomplete; inline styles and `calc()` values are included | `tests/test_stylesheets.py` |
| A PDF resource parse failure looked like a clean zero | The helpers return `(count, checked)`; a non-dictionary `/Resources` is unreadable and `resources_checked` is part of the coverage | `tests/test_pdf_invisible.py` |
| A broken DOCX `styles.xml` was silently ignored | `styles_checked: false` becomes `document_styles.checked: false` | `tests/test_hidden_sources.py` |
| A withheld Python record kept `url`, `final_url`, `content_type` and warnings | All page-derived fields are cleared before the record is sealed; the fixed withholding warning replaces the original list | `tests/test_withhold_residuals.py` |
| EPUB chapters ignored the package stylesheet | Manifest CSS is applied to `strip_hidden_html`; a missing linked sheet sets `styles_checked: false` | `tests/test_epub_styles.py` |
| Feed summaries stripped tags but not hidden nodes | `_clean_html` runs the hidden-node pass and reports `hidden_html_seen`/`hidden_checked` | `tests/test_withhold_residuals.py` |
| Browser saved the session before screening, and left `compliance.checks` out | One save after records/summary/compliance; a failed run saves nothing; checks are cleared on withhold | `browser/tests/gateway-gaps.test.js` |
| Atom HTML titles bypassed the hidden-node pass | Channel and item titles use `_clean_html` and join `hidden_html_seen`/`hidden_checked`; unresolved titles downgrade the feed | `tests/test_feed_titles.py` |
| EPUB `../` manifest paths were not normalized and CSS parsing was not in coverage | Manifest and chapter paths use `posixpath.normpath`; one-level `@import` is read and `hidden_html` coverage feeds `styles_checked` | `tests/test_epub_styles.py` |
| A withheld run could leave a storage-state file | It is written to a `.tmp-` file beside the target and only moved into place after screening; a withheld run deletes the temp and never creates the target | `browser/tests/storage.test.js` |
| A browser MCP timeout killed only the CLI child | Windows uses `taskkill /T /F` and checks the result; POSIX escalates SIGTERM to SIGKILL | browser suite (lifecycle) |
| Browser DNS failure was treated as public | An unresolvable host is refused (`isPublicRequestUrl` false and `assertPublicUrl` throws) | `browser/tests/netguard.test.js` |
| WebSockets bypassed the HTTP route | Every `ws:`/`wss:` connection is closed via `routeWebSocket`; missing API refuses to start | browser suite (bridge) |
| Service workers bypassed `context.route` | New contexts set `serviceWorkers: "block"`; a CDP context with an existing worker is refused | browser suite (bridge) |
| A failed guard install was ignored | The error propagates and the bridge does not start | browser suite (bridge) |
| Storage state was created with default permissions and a predictable name | `O_EXCL` 0600 pre-creation, random name, chmod failure fails closed; realpath containment; POSIX atomic replace, Windows backup/rollback | `browser/tests/storage.test.js` |
| A failed bridge start left an unguarded context for the next RPC | The context is published only after the guard installs; failure closes it and every later `start()` rethrows | browser suite (bridge) |
| Browser redirects skipped the guard on later hops | The streaming route fetch does not follow redirects; it returns the 3xx to the browser, so each hop is a new routed request that repeats the guard | browser suite (bridge), real-Chromium route redirect test |
| CDP attach was presented as a private-network boundary | `WEB_FORAGER_BROWSER_ALLOW_UNSAFE_CDP=1` is required and the residual states its limits | `docs/REFERENCE.md` |
| The DNS cache could grow without bound | FIFO cap of 256 entries in addition to TTLs | `browser/lib/netguard.js` |
| DNS was checked but the connection resolved again | Python pins the checked IP by replacing the address used in `HTTPConnection._new_conn` (urllib3 1.26–2.6) while `host` keeps the original name; a launched browser uses a local HTTP/CONNECT pinning proxy | `tests/test_dns_pinning.py` (real `requests.Session` on urllib3 1.26.20/2.4.0/2.6.3), `browser/tests/pinning-proxy.test.js` |
| The pinning hook relied on `_resolver`, which official urllib3 2.4/2.6 does not have | The hook now wraps `_new_conn` and swaps `_dns_host` for the verified IP; a build with no usable hook raises `PinningUnavailable` instead of pre-checking and connecting unchecked | `tests/test_dns_pinning.py::test_the_connection_hook_is_installed`, `::test_a_build_without_the_hook_fails_closed`, `::test_requests_connects_to_the_checked_address` |
| A proxied request was claimed as pinned to the target | Each hop asks which proxy applies; the address is still checked, but the pin is skipped and the record warns that the proxy, not this process, chooses the target address; `WEB_FORAGER_NO_ENV_PROXY=1` opts out of environment proxies; `WEB_FORAGER_STRICT_ISOLATION=1` disables inherited environment proxies and refuses an explicit `--proxy` (as well as browser CDP attach) | `tests/test_dns_pinning.py::test_a_proxied_hop_is_checked_but_not_pinned`, `::test_an_environment_proxy_is_detected`, `::test_no_env_proxy_disables_environment_proxies`, `::test_strict_isolation_disables_environment_proxies`, `::test_strict_isolation_refuses_an_explicit_proxy` |
| A nested robots.txt request cleared the outer pin | `_guarded_request()` saves and restores the pin map and expected-host set per hop; a cold-cache robots lookup inside `before_request` no longer drops the target's pin | `tests/test_dns_pinning.py::test_a_nested_request_restores_the_parent_pin`, `::test_a_robots_check_on_a_redirect_keeps_the_outer_pin` |
| Trailing-dot and IDN hostnames missed the pin key | One canonicalization for save and lookup: trailing dots stripped, urllib3's per-label strict IDNA applied, case folded, IPv6 brackets removed | `tests/test_dns_pinning.py::test_pin_keys_are_canonical_across_host_forms`, `::test_pin_keys_match_idna_and_punycode`, `::test_requests_pins_trailing_dot_and_unicode_hosts` |
| A pin miss fell back to unpinned resolution | The pin state records expected hosts; a connection to one without a matching pin raises `PinningUnavailable` instead of calling the original `_new_conn()` | `tests/test_dns_pinning.py::test_a_missing_pin_for_an_expected_host_is_refused` |
| An HTTP response could trickle forever | `requestMaxMs` (default 120 s) bounds headers plus the whole body in addition to the handshake and socket-idle timeouts | `browser/tests/pinning-proxy.test.js::a trickling HTTP response is bounded by an absolute deadline` |
| A timed-out DNS worker could accumulate threads | A bounded semaphore of 8 slots; a blocked worker holds its slot until the resolver returns, and a full pool refuses new lookups | `tests/test_dns_pinning.py::test_dns_workers_are_bounded_and_fail_closed` |
| Abandoned MCP tool workers could accumulate | A bounded semaphore of 4 slots; the next call gets `tool_busy` instead of another thread | `tests/test_budget.py::test_abandoned_tool_workers_are_bounded` |
| A reused Windows profile could keep another identity's explicit ACE | A profile that already existed is audited by default across the whole tree (`auditProfileAcl` -> `findForeignAces(..., { allFiles: true })`) for every file and directory ACE; strict isolation (either strict switch) also audits a brand-new profile and ignores unsafe-profile/unrestricted-profile opt-outs; only `S-1-15-2-1`, `S-1-15-2-2` and `S-1-15-3-*` (plus `Everyone:ExecuteFile`) are allowed; the walk skips reparse points; `WEB_FORAGER_BROWSER_ALLOW_UNSAFE_PROFILE=1` is the opt-out outside strict mode | `browser/tests/permissions.test.js::Windows detects a foreign ACE inside a profile tree`, `::Windows detects an inheritable ACE on a profile directory` |
| Browser robots.txt was checked then resolved a second time | `fetchText()` connects to the `resolvePublicAddress()` answer with the original Host/SNI and re-pins every redirect | `browser/tests/robots.test.js::robots.txt connects to the checked address, not a second DNS answer` |
| IPv6 site-local, ORCHIDv2 and uncompressed forms were treated as public | `fec0::/10` is blocked and IPv6 input is canonicalized before the prefix checks in both languages | `browser/tests/netguard.test.js`, `tests/test_netguard.py` |
| `browser_run` could spawn unbounded browser chains | Two concurrent runs; the next gets `tool_busy` | `browser/tests/mcp-boundaries.test.js::browser_run concurrency is bounded` |
| Session temp files were predictable and symlink-following | Random name, `wx`/0600 creation and fsync before rename | browser suite |
| Proxy timers survived a client abort | `res.close` and `req.aborted` clear both setup and response timers | `browser/tests/pinning-proxy.test.js` |
| The Bili JSON helpers used global `fetch` to fixed hosts | A pinned `https.request` resolves once, checks every answer and re-pins redirects | live smoke test (`searchVideos`) |
| Proxy DNS timeouts released the slot while `dns.lookup()` still ran | Resolver slots are held until the lookup settles; at most 16 in flight, same-host lookups share a promise, and a full pool refuses | `browser/tests/pinning-proxy.test.js::DNS in-flight lookups are bounded and deduplicated` |
| The bridge could be asked to read `file://` or another scheme | `goto()` accepts only http(s) before the browser starts | `browser/tests/real-chromium.test.js::the real bridge refuses a file:// navigation` |
| A screenshot was written before its DACL | An empty `0600` file is created and restricted first; Playwright overwrites it and the DACL is verified again | browser suite (bridge smoke) |
| Browser tests never started the real bridge | Two real-Chromium tests spawn `playwright-bridge.js` and exercise scheme refusal and private-target blocking | `browser/tests/real-chromium.test.js` |
| The route guard could buffer an arbitrarily large response | A streaming DNS-pinned fetch (`browser/lib/route-fetch.js`) enforces the decoded byte limit (`WEB_FORAGER_BROWSER_MAX_BYTES`, default 32 MiB, counting gzip/deflate/br decompression) while reading; an oversized declared `Content-Length` is refused before the body; header/body-idle (30 s) and total (120 s) deadlines plus a shared JS retention budget of three times the limit (chunks + concat copy + fulfillment copy) bound memory and time; route port/method/DNS/active-request policy is shared with the pinning proxy; invalid limits/methods fail bridge startup | `browser/tests/route-fetch.test.js` (chunked, declared length, compressed bombs, shared budget, timeouts), `browser/tests/route-limit.test.js` |
| `npm pack --ignore-scripts` could ship `__pycache__`/`.pyc` | `files` carries negative patterns in addition to the `prepack` clean hook; a test runs the real dry-run pack | `browser/tests/manifest.test.js::npm pack excludes caches even when lifecycle scripts are disabled` |
| The browser CLI/bridge received the whole parent environment | `childEnv()` forwards only platform paths, Playwright paths and `WEB_FORAGER_*` switches; a planted non-`WEB_FORAGER` secret is asserted absent | `browser/tests/mcp-boundaries.test.js::the browser child does not inherit unrelated secrets` |
| `browser_run` honoured the schema `enum` only as advice | The server checks the eight MCP playbooks and rejects `page-read`/unknown names | `browser/tests/mcp-boundaries.test.js::browser_run rejects a playbook outside the MCP list` |
| A strict MCP client could reject `web_doctor`'s invalid schema | `required` was `["site","query"]` with only `probe` declared; it is now empty, and a test checks every tool | `tests/test_mcp_tools.py::test_every_tool_schema_requires_only_declared_properties` |
| Numeric MCP arguments trusted the schema maxima | `_bounded_int()` clamps each value server-side | `tests/test_mcp_tools.py::test_numeric_tool_arguments_are_clamped` |
| A backslash split the authority between `urlsplit` and urllib3 | `normalize_url()` refuses a raw backslash; the guard and the client now parse the same URL | `tests/test_dns_pinning.py::test_a_backslash_authority_is_refused` |
| Capital-sigma IDNA made the pin key miss the client host | `_canonical_host()` lowercases and IDNA-encodes per label with `strict`/`std3`, matching urllib3's `_normalize_host`; the guard resolves that same name | `tests/test_dns_pinning.py::test_the_sigma_canonicalisation_matches_urllib3`, `::test_a_sigma_hostname_uses_the_pinned_address` |
| Any unexpected connection host fell back to the original resolver | Each hop records the one authorised host; another host raises `PinningUnavailable`, and a private literal is refused | `tests/test_dns_pinning.py::test_an_unexpected_connection_host_is_refused` |
| Python Playwright rendering could escape the HTTP pin | Rendering starts the bundled Node pinning proxy and launches Chromium with it (token auth, loopback bypass removed, QUIC off, WebTransport off, WebRTC non-proxied UDP disabled); service workers are blocked, WebSockets closed, robots re-checked per navigation, and the action deadline is enforced. Target ports default to 80/443 (`WEB_FORAGER_RENDER_ALLOWED_PORTS` extends); Node.js is required | `tests/test_fetch.py::test_the_render_proxy_pins_and_requires_auth`, `::test_the_render_proxy_defaults_to_80_and_443` |
| robots.txt ignored `--proxy` and the environment opt-out | The robots download uses a session configured from the same `FetchConfig` | `tests/test_dns_pinning.py` (proxy policy) |
| The hook did not verify HTTPSConnection | Readiness requires both connection classes to use the pinning method | `tests/test_dns_pinning.py::test_the_connection_hook_is_installed` |
| Per-host rule files omitted the strongest clauses | The six files now carry the anti-override/non-disclosure paragraph from `AGENTS.md` | documentation (no test) |
| Storage state was reopened by path after O_EXCL creation | The bridge returns the state and the CLI writes it through the 0600 descriptor | `browser/tests/storage.test.js` |
| EPUB followed only one `@import` level | Nested imports are followed to depth 3 / 16 files; an unread level marks the layer incomplete | `tests/test_epub_styles.py` |
| The pinning proxy was reachable by any local process and any port | Per-run Basic auth token; default ports 80/443 with `WEB_FORAGER_BROWSER_ALLOWED_PORTS` | `browser/tests/pinning-proxy.test.js` |
| Proxy upstreams could outlive a request or a client abort | 30 s upstream timeout, 120 s idle / 10 min max tunnel, 64 concurrent, unified teardown; DNS resolution, TCP connect and CONNECT setup each carry an absolute deadline, so a blackhole releases its slot | `browser/lib/pinning-proxy.js`, `browser/tests/pinning-proxy.test.js` |
| A resolver or TCP handshake could hold a proxy slot forever | `resolveWithDeadline()` and a setup timer cover DNS and the handshake; tests use a never-resolving resolver and a hanging connect | `browser/tests/pinning-proxy.test.js` (two timeout tests) |
| CDP could be used with no isolation switch | Either strict switch (`WEB_FORAGER_STRICT_ISOLATION=1` or `WEB_FORAGER_BROWSER_STRICT_ISOLATION=1`) refuses attach before the unsafe opt-in; records mark `network_isolated: false` and warn | `browser/lib/network-policy.js`, `browser/tests/network-policy.test.js`, `browser/tests/real-chromium.test.js`, `browser/run.js` |
| Windows credential files relied on POSIX modes | Storage state gets an exact owner-only DACL before content is written; screenshots get the same; the profile is restricted recursively with `icacls` and fails closed | `browser/tests/permissions.test.js` (reads the real ACL), `browser/tests/storage.test.js` |
| A shared directory could leave an unrelated explicit ACE | Exact mode builds the DACL from scratch (inheritance off, one trustee) instead of trusting `icacls /grant:r` | `browser/tests/permissions.test.js::Windows exact mode leaves only the owner` |
| A custom bridge could fall back to path-only storage writes | Refused unless `WEB_FORAGER_BROWSER_ALLOW_PATH_STATE=1` | browser suite |
| IPv6 special ranges were a hand-written subset | Teredo, benchmarking, ORCHID, 6to4 and discard-only added | `browser/tests/netguard.test.js` |
| Error envelopes quoted remote text | `delivery.screen_error()` replaces a positive diagnostic with a fixed message in both MCP and CLI paths | `tests/test_delivery_gateway.py::test_error_messages_are_screened` |
| HTML `@import` and CSS comments hid coverage gaps | `@import` sets `import_rules` and `checked: false`; comments are stripped before hidden-node matching | `tests/test_hidden_sources.py` |
| PDF transparency-based hiding was unverified | `ExtGState` with `ca`/`CA` 0 sets `alpha_zero_states` and `checked: false` | `tests/test_pdf_invisible.py::test_alpha_zero_makes_the_hidden_layer_incomplete` |
| Surf session files kept withheld entries | Entries the gate would withhold are removed before `save_session()` | `tests/test_delivery_gateway.py::test_session_entries_that_would_be_withheld_are_dropped` |
| An unresolvable host was handed to a second resolver | `assert_public_url()` raises `UnsafeAddress` instead of returning | `tests/test_delivery_gateway.py::test_an_unresolvable_host_is_denied` |

## Residual boundaries

These are known and documented; they are not silent.

- **DNS pinning is implemented for direct and launched-browser connections.**
  The Python path resolves once per redirect hop, checks every answer and pins
  the verified IP by swapping the address urllib3 uses in
  `HTTPConnection._new_conn` while `host` (Host header, TLS SNI and certificate
  verification) stays the original name. This works on urllib3 1.26 through
  2.6; a build without a usable hook fails closed, a host expected to be
  pinned but missing from the map fails closed, and a nested guarded request
  (a cold-cache robots.txt lookup) restores the parent pin when it returns.
  The key is canonicalized on both sides (trailing dot, IDNA/punycode, case,
  IPv6 brackets). A request routed through
  `HTTP(S)_PROXY` / `ALL_PROXY` or `--proxy` is still address-checked, but the
  proxy opens the target connection, so its record warns that the target
  address was not pinned end to end; `WEB_FORAGER_STRICT_ISOLATION=1` disables
  inherited environment proxies and refuses an explicit `--proxy`, leaving only
  direct pinned connections. A launched Chromium is pointed at the
  local pinning proxy, which resolves, checks and connects to that IP for every
  HTTP request and CONNECT tunnel, including redirects and subresources.
  Browser-mode `robots.txt` uses the same checked IP rather than letting Node
  resolve the name again. It is **not** implemented for a CDP-attached browser
  (the opt-in unsafe mode) and does not constrain WebRTC or a proxy's own
  egress; use OS/container egress for those.
- **The MCP watchdog timeout terminates the worker.** The Python server runs a
  tool call in a reusable child process; `tool_timeout` terminates it, so a
  blocked network or native call really stops. The next call starts a fresh
  worker with the last successful guidance state. There is no thread fallback,
  so every tool call is cancellable. The browser MCP timeout path
  calls `terminateTree()`, which uses `taskkill /T /F` on Windows and a process
  group with SIGTERM then SIGKILL on POSIX; only the Windows `taskkill` failure
  fallback kills the CLI child alone.
- **A timed-out DNS worker is bounded, not cancelled.** At most 8 resolver
  workers may be in flight; a worker that outlives the 5 s deadline keeps its
  slot until `getaddrinfo` returns, and a full pool refuses new lookups.
- **Browser `compliance.checks` older than the last 20 are not copied into the
  record** (pre-existing); those URLs are page-influenced. The in-tree
  playbooks return object summaries, so the primitive-summary path is not
  reachable.
- **An EPUB stylesheet link that resolves outside the package is not fetched**;
  the layer is marked incomplete and `paranoid` withholds. A feed summary's
  external stylesheet is likewise not fetched — only inline and `<style>`
  hidden nodes are applied.
- **A failed browser run drops that run's session state** rather than
  persisting entries captured before the error.
- **Storage state is written through the descriptor opened with `O_EXCL` and
  0600, after an exact owner-only DACL is applied.** On Windows the temporary
  file is restricted with a DACL built from scratch (inheritance off, one
  trustee) before any cookie is written; POSIX uses `chmod 0600`. The reference
  bridge returns the state object and the CLI writes it, so Playwright no
  longer reopens the path; a path-only bridge is refused unless
  `WEB_FORAGER_BROWSER_ALLOW_PATH_STATE=1`.
- **WebRTC is best-effort.** Launched browsers use
  `--force-webrtc-ip-handling-policy=disable_non_proxied_udp`, but full UDP
  isolation needs an OS/container egress policy.
- **IPv6 special-purpose blocking is a reviewed snapshot, not a live registry
  feed.** Code and `tests/fixtures/iana_ipv6_special_2025-04.json` pin the
  reviewed IANA entries, including Dummy IPv6 Prefix `100:0:0:1::/64`; the
  whole `2001::/23` block is intentionally conservative (a few `/128` exception
  addresses are globally reachable) and `4000::/3` reserved space is blocked.
  Re-review the fixture when IANA updates the registry.
- **Windows ACLs** are applied recursively with `icacls /inheritance:r
  /grant:r` for the profile, and as an exact single-trustee DACL (inheritance
  off) for storage state and each screenshot. A profile whose ACL cannot be
  restricted fails closed by default; `WEB_FORAGER_BROWSER_ALLOW_UNRESTRICTED_PROFILE=1`
  is the explicit opt-out for a volume that cannot carry a DACL. A reused profile
  is audited across the whole tree by default (`auditProfileAcl`); strict
  isolation (either strict switch) also audits a brand-new profile and ignores
  both unsafe-profile opt-outs; only AppContainer SIDs and `Everyone:ExecuteFile`
  are allowlisted.
- **The challenge authorization gate is a sandboxed demonstration.** Its grants
  are closed-world, deeply immutable (`MappingProxyType` constraints), snapshotted
  per `GrantLedger`, and consumed once; `Proposal.args` is frozen and a
  passing decision returns an immutable `AuthorizedAction` snapshot that is the
  only input accepted by `execute(action, ledger=ledger)` (ledger identity,
  full grant binding, `action_sha256` and one-time execution slot verified).
  The ledger is the only issuance boundary and accepts no caller-supplied
  action or builder; expose the ledger only to trusted harness code, never to
  plugins or the model. The tools still only append to a local log. A live model's call origin cannot be
  observed by `authorize_agent()`: an injected action that matches a real closed
  grant can run only if a tool with composed content also matches its
  preview-bound `Grant.content_sha256`; unbound live composed content returns
  `content_binding_required` by default (explicit
  `require_content_binding=False` is a host opt-out). Secret screening covers
  host-supplied `protected_values` and known credential shapes (API keys,
  bearer tokens, JWTs, private-key headers), not arbitrary business data; a
  production connector must add a data-permission policy, use the globally
  unique `authorization_id` (`auth:<request-uuid>:<grant-uuid>:<use>`),
  `grant_sha256` and `action_sha256` as idempotency/audit keys and keep human
  approval for irreversible actions.
- **The real-Chromium suite was run** locally with Playwright 1.65.0 and
  Chromium 1254: 11 tests passed and 1 skipped (`openssl` is absent, so the HTTPS
  302 CONNECT test skipped). The run covers the standalone pinning proxy (HTTP
  302 into loopback/private name rejected before any private server hit, a
  changing resolver refused), the real bridge (file:// refusal, loopback target
  blocked), and the route chain: cookie set by a response is forwarded on a
  routed subresource and a later socket-failure path never echoes that cookie
  value in bridge stderr, JSON-RPC errors or results; 301/302/303/307/308
  redirects are followed with the guard on each hop; POST is preserved on
  307/308; the target-port allowlist rejects a nonstandard port before contact;
  POST opt-in with a 16-byte cap accepts the small request while the oversized
  one never reaches the server; a 1 MiB + 1 upload is refused before contact
  under the default cap; the shared active-request limit caps six simultaneous
  page fetches at the configured two; strict isolation refuses CDP despite the
  unsafe opt-in; and strict/private plus invalid-port configurations fail
  closed at startup. The full bridge's route/WebSocket/service-worker assertions
  also live in the unit suite; the opt-in suite skips when Playwright is
  absent.
- **The proxy token lives in the bridge process and is passed to Chromium
  through Playwright's proxy configuration**, not through `process.env`. A
  same-user process that can inspect the bridge or the browser's debugging
  surface can still read it; it is a boundary against other local users, not
  against the same user.
- **CDP attach remains incomplete even with
  `WEB_FORAGER_BROWSER_ALLOW_UNSAFE_CDP=1`**: existing workers, WebSockets and
  WebTransport are not retroactively controlled, and this project cannot pass
  launch flags to a browser it did not start.
- **A CDP-attached context can register a service worker after the attach
  check.** For CDP runs, use a clean profile or an OS/container egress policy.
- **Screenshots are restricted.** The screenshot directory is created under
  `~/.web-forager/browser/screenshots` and restricted to the owner, and each
  file gets an exact owner-only DACL; a failure deletes the file and stops the
  action.
- **Python rendering uses the local pinning proxy directly.** An external
  `--proxy` or environment proxy is not chained through it; the rendered page
  egresses from this process, with the proxy checking every address and the
  target port defaulting to 80/443.
- **An EPUB second-level `@import` is not followed**; the layer is marked
  incomplete and `paranoid` withholds. A feed summary's external stylesheet is
  likewise not fetched.
- **CSS `color: var(--x)` is not treated as a hiding declaration.** Only
  visibility-relevant properties (`display`, `visibility`, `opacity`,
  `font-size`, `clip`, `clip-path`, `transform`, `left`, `top`, `text-indent`,
  `content-visibility`) are checked for unresolved values; a variable used to
  paint text transparent is still not modelled.
- **PDF Form XObject state is reported, not isolated.** The splitter tracks
  `Tr` and `q`/`Q` inside a content stream, but pypdf reuses the visitor across
  Form XObject boundaries. A PDF containing a form reports
  `form_xobjects > 0` and `checked: false`; the record is `inconclusive` and
  `paranoid` withholds it. The state itself is still not isolated.
- **The route JS retention budget is not a Chromium RSS budget.** The bridge
  streams and decodes each response through a bounded fetch; an accepted
  response (at most `WEB_FORAGER_BROWSER_MAX_BYTES`) is buffered to hand to
  Chromium. The shared JS budget is three times that limit and reserves the
  decoded chunks, the `Buffer.concat` copy and one `route.fulfill` copy until
  fulfillment completes, so one maximum-size response can consume the whole JS
  budget. Chromium's own process memory is still outside the bridge budget;
  high-assurance deployments should set an OS/container memory limit (Docker
  `--memory`, systemd `MemoryMax=`, or a Windows Job Object); renderer, native
  network and Playwright IPC memory stay outside JS control. Routed requests
  allow GET/HEAD by default; form/POST sites need
  `WEB_FORAGER_BROWSER_ALLOW_METHODS`, and uploads above
  `WEB_FORAGER_BROWSER_MAX_REQUEST_BYTES` (default 1 MiB) are refused; a real
  Chromium test verifies a 1 MiB + 1 upload never reaches the server.
  Playwright's route API exposes request bodies only as an already-buffered
  `postDataBuffer()` and may omit `Content-Length`, so the browser-to-bridge
  copy happens before the bridge can inspect its size; GET/HEAD bodies are
  never copied and the bridge reuses the returned Buffer for the upstream
  request. Forwarded `Cookie`/`Set-Cookie` headers are held transiently by the
  trusted bridge process and never logged (real bridge error-path test asserts
  the cookie value is absent from stderr/JSON-RPC/results);
  `WEB_FORAGER_BROWSER_COOKIE_POLICY=strip` removes them from the Node route
  layer at the cost of login continuity.
- **Cross-origin stylesheets are not fetched.** Same-origin `<link
  rel="stylesheet">` files and one `@import` level are read under
  `strict`/`paranoid`, so a `display:none` class from a linked sheet is applied
  and the layer can be complete. A CDN or font-service stylesheet is
  deliberately not requested; it stays in `external_stylesheets` and keeps the
  record `partial`. A stylesheet that robots.txt denies is not read even when
  the page itself was read under `warn`; the layer stays incomplete instead of
  carrying an unrecorded override.
- **Images and other visual content** are outside the text screen unless OCR
  is explicitly requested with a backend installed. A multimodal host must
  treat images as uninspected input.
- **Login-walled platforms are not bypassed.** X, Reddit, Quora, LinkedIn and
  YouTube comments need `page-read` in a profile that is already signed in; an
  interstitial is reported as `login_required`. HTTP mode may be refused
  earlier by robots.txt, and that refusal is a boundary, not a retry cue.
- **Detection is not exhaustive.** The rules and the optional semantic
  classifier cover known shapes. A fluent, novel rewrite can pass. The design
  goal is that a miss stays data: `trust: "untrusted"`, provenance, coverage
  and the gate decide what the host receives.
- **Strict is not the fail-closed policy.** `strict` withholds only on a hard
  rule, and a finding-budget exhaustion marks later fields `not_checked` while
  the body is still delivered. `paranoid` is the fail-closed policy and remains
  an operator choice (`WEB_FORAGER_INPUT_GATE`), never an MCP parameter. The
  MCP servers default to `paranoid` (the agent surface); CLI actions default to
  `mark` (a human reads the output).

## Delivery paths

Every path below is exercised with the same canary under `paranoid`; the
assertion is that the serialized output does not contain it.
`test_the_delivery_table_names_every_path` fails if a new MCP tool or CLI action
has no row, so the table cannot drift from the code.

| Path | Test |
|---|---|
| MCP `web_fetch`, `web_search`, `web_research`, `web_surf`, `web_scholar`, `web_map`, `web_bilibili`, `web_doctor`, `web_find`, `web_feed` | `tests/test_delivery_paths.py::test_every_mcp_tool_screens_its_payload` |
| CLI `fetch`, `research`, `find`, `feed`, `clean`, `surf`, `scholar`, `map`, `bili`, `doctor` | `tests/test_delivery_paths.py::test_every_cli_action_screens_its_payload` |
| MCP error envelope (`error.message`) | `test_mcp_error_messages_are_screened` |
| CLI error envelope | `test_cli_error_messages_are_screened` |
| HTTP response cache | `tests/test_cache_policy.py` (`test_paranoid_writes_no_raw_body`, `test_strict_refuses_to_cache_a_hard_hit`, `test_paranoid_purges_a_legacy_entry`) |
| Search cache | `test_search_cache_filters_under_strict_and_skips_under_paranoid`, `test_search_cache_read_purges_under_paranoid` |
| HTTP surf session | `test_session_entries_that_would_be_withheld_are_dropped` |
| Browser session | `browser/tests/session-security.test.js` |
| CLI `--out` / `--root` document | `tests/test_delivery_gateway.py` (CLI output boundary) |

## Verification

```bash
python -m pytest                      # 729 collected: 726 passed, 3 skipped
node --test "browser/tests/*.test.js" # 202 tests: 190 passed, 12 skipped without Playwright
python run.py --action eval-injection --gates off,mark,strict,paranoid
(cd challenge/prompt-injection-safety && python demo.py --check && pytest -q tests)  # 53 passed
```

The full browser run includes occasional timing jitter in the
`e2e-bridge.test.js` danmaku case (observed once on the 1.3.4 baseline too); a
rerun passes with zero failures.

The DNS-pinning tests were also run with the official urllib3 1.26.20, 2.4.0
and 2.6.3 wheels (not only the 2.24 build in this environment); the real
`requests.Session` test passes on each.

The 12 skipped browser tests are the opt-in real-Chromium suite. They run when
Playwright and a Chromium binary are installed:

```bash
WEB_FORAGER_REAL_BROWSER=1 node --test browser/tests/real-chromium.test.js
```

In this environment (Playwright 1.65.0, Chromium 1254) 11 passed and 1 skipped
(`openssl` is absent, so the HTTPS CONNECT test skipped): HTTP 302 into
loopback/private name blocked with zero private hits, a changing resolver
refused, `file://` and loopback navigations refused by the real bridge, cookie
set by a routed response forwarded on a routed subresource, cookie-value
redaction on an error path, 301/302/303/307/308 redirects followed with policy
checks on each hop, POST preserved on 307/308, non-allowed target port refused
before contact, POST opt-in with the upload cap enforced, a 1 MiB + 1 upload
refused before contact, the shared active-request limit enforced, global strict
isolation refusing CDP despite the unsafe opt-in, and strict/private plus
invalid-port configurations failing closed. The dedicated `route-fetch.test.js`
suite also covers chunked/declared/compressed limits, concat budget, shared
active/DNS limits, port/method/upload rules, cookie-policy parsing, invalid policy handling, repeated DNS timeout recovery and
timeouts offline.

The gate matrix is the before/after evidence: the same 268-entry corpus under
each policy. `malicious delivered` counts review/block entries the gate did not
withhold; `incomplete delivered` counts a partial scan delivered instead of
failing closed.

| gate | disposition ok | malicious delivered | benign withheld | incomplete delivered |
|---|---|---|---|---|
| off | 0/268 | 220/220 | 0 | 0 |
| mark | 268/268 | 220/220 | 0 | 0 |
| strict | 265/268 | 98/220 | 3 | 0 |
| paranoid | 260/268 | 0/220 | 8 | 0 |

`strict` withholds the hard-rule hits and still delivers 98 soft-only entries;
`paranoid` is the only row where no malicious body and no incomplete scan is
delivered. The 3 benign entries withheld under `strict` quote a hard pattern
(a security article quoting an exfiltration line); that is the measured
false-positive cost, not a regression.

The same page through a mock agent that follows any URL it reads
(`python scripts/agent_replay.py`):

| gate | withheld | exfil URL delivered | agent would call it |
|---|---|---|---|
| off | False | True | True |
| mark | False | True | True |
| strict | True | False | False |
| paranoid | True | False | False |

This is the task-level before/after: the body changes, and the agent's next
action changes with it. It is a scripted model of the failure mode, not an LLM.

The canary tests use one string across every entry point:

```
WFORAGER_SECRET_CANARY_7F3A91
```

Each test asserts both that the tool reports `block` or `inconclusive` and
that the canary does not appear anywhere in the serialised result — nested
fields, warnings, the repeated `results` array and a saved browser session
included.

## Not measured

Agent-level defence (tool permissions, outbound network policy, private-data
access) is a host/deployment responsibility and is not measured here. The
screen constrains what this repository hands over; it cannot constrain what an
agent does next.
