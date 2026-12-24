# Changelog

## 1.3.5 — 2026-12-24

Stable release of the 1.3.5 line. The beta notes below record every step; this
is the summary of what 1.3.5 delivers.

### Network isolation and rendering

- **Strict isolation is fail-closed across both runtimes.** `WEB_FORAGER_STRICT_ISOLATION=1` conflicts with `allow_private`/`WEB_FORAGER_ALLOW_PRIVATE` are rejected instead of disabling DNS pinning, including the render proxy, bridge and CLIs. Browser and Python explicit IPv6 special-range tables now agree across Python 3.10.14, 3.10.15 and 3.12: `2001::/23`, `2002::/16`, `3fff::/20`, `4000::/3`, NAT64, `100::/64` and IANA Dummy IPv6 Prefix `100:0:0:1::/64`; Browser compares 128-bit prefixes numerically.
- **One shared browser egress policy.** The pinning proxy and route-fetch share port allowlisting (80/443 default), active-request and DNS in-flight limits, fail-closed invalid-port handling and DNS diagnostics. Python rendering and the proxy also enforce GET/HEAD by default plus `WEB_FORAGER_BROWSER_ALLOW_METHODS` / `WEB_FORAGER_BROWSER_MAX_REQUEST_BYTES` (1 MiB default, declared and streaming checks); Playwright's pre-bridge buffering and Chromium native memory remain documented OS/container boundaries.
- **Python and Browser DNS pinning remain checked end to end.** Python direct HTTP pins every checked address per hop through urllib3 1.26–2.6; launched Chromium and Python Playwright rendering use the authenticated local pinning proxy. External proxies, unsafe CDP and WebRTC UDP are documented non-isolated boundaries requiring OS/container egress policy.

### Authorization gate and content boundary

- **The prompt-injection challenge gate is execution-bound.** Grants are closed-world, deeply immutable and snapshotted per `GrantLedger`; `Proposal.args` and `AuthorizedAction` are frozen; the ledger alone constructs and validates actions (private issuance, no caller-supplied builder) and commits grant uses transactionally after construction/validation. `execute(action, ledger=ledger)` verifies ledger identity, full grant binding, `action_sha256` and one-time execution, rejecting forgery, mismatch and replay. Live model content is preview-bound (`Grant.content_sha256`) by default with explicit `require_content_binding=False` host opt-out.
- **The content screen remains fail-closed by policy.** The 268-entry corpus scores 268/268; `paranoid` delivers no malicious body (0/220) and is the MCP default; CLI defaults to `mark` for a human reader. Secret exfiltration and protected values are screened in the gate, and hidden/visual boundaries are documented in `SECURITY_AUDIT.md`.

### Measured

- Python: 729 collected, 726 passed, 3 skipped (CI covers 3.10.14, 3.10.15 and 3.12).
- Browser offline: 202 tests, 190 passed, 12 skipped; real Chromium (Playwright 1.65.0 / Chromium 1254): 11 passed, 1 skipped (`openssl` absent).
- Challenge: 53 passed; `python demo.py --check` matches regenerated expected results and tool logs.
- `npm pack --dry-run`: 97 files; unpacked tarball binary scan had no local paths or credential patterns.

### Residual

- Chromium native/renderer/IPC memory and Playwright request-body buffering are outside the bridge's JS budget; high-assurance deployments need OS/container memory limits.
- External proxies choose the target IP, and unsafe CDP / WebRTC UDP need independent OS/container egress policy.
- DNS worker pools are hard-bounded but non-cancellable; saturated pools fail closed until the resolver settles.
- CSS `color: var()`, cross-origin CSS, images without OCR, PDF Form XObjects, screenshots and novel paraphrases remain text-screen boundaries.
- The challenge gate is a sandboxed demonstration; production connectors need their own data-permission, approval and idempotency policies.

## 1.3.5-beta.6 — 2026-12-24

Strict-audit follow-up to 1.3.5-beta.5: Browser `100:0:0:1::/64` (IANA Dummy
IPv6 Prefix) coverage, ledger-controlled action issuance, and transactional
grant consumption.

### Fixed

- **Browser IPv6 guard now blocks IANA `100:0:0:1::/64` (Dummy IPv6 Prefix).** Python's explicit block list also adds `100:0:0:1::/64`, `64:ff9b:1::/48` and `::/128` so classification does not depend on Python patch-version `is_reserved` behaviour. A versioned fixture (`tests/fixtures/iana_ipv6_special_2025-04.json`) drives both Python and Browser tests: every listed special/reserved sample is refused by `isBlockedIp`/`resolvePublicAddress`/`isPublicRequestUrl`/`assertPublicUrl` (Python: explicit membership, `_blocked_ip` and `assert_public_url`), with public IPv6 controls still allowed.
- **`GrantLedger` is the only action issuance boundary.** Removed the public `issue_action(index, build_callback)` and `try_consume()`. The private `_issue_action()` accepts no builder: under the ledger lock it re-checks the immutable grant, schema, constraints, content binding and digests, constructs `AuthorizedAction` itself and validates the exact action against the grant before registering it. `consume_execution()` / `execute()` additionally re-validate the registered action's complete grant binding, rejecting mismatch as well as forged identity and replay. Ledger objects remain harness-only capabilities and must not be exposed to plugins or models.
- **Grant consumption is transactional.** The grant counters are decremented and the action registered only after construction and validation succeed under the lock; a construction/validation failure leaves the grant use untouched, and concurrent callers cannot both consume the last use. This corrects the beta.5 release note: beta.5 decremented before calling its builder.
- **Docs and tests:** challenge README/THREAT_MODEL/SUBMISSION, `SECURITY_AUDIT.md` and version metadata updated; challenge expected results/tool logs regenerated.

### Measured

- Python: 729 collected, 726 passed, 3 skipped.
- Browser offline: 202 tests, 190 passed, 12 skipped; real Chromium (Playwright 1.65.0 / Chromium 1254): 11 passed, 1 skipped (`openssl` absent).
- Challenge: 53 passed; `python demo.py --check` matches the regenerated expected results and tool logs.

## 1.3.5-beta.5 — 2026-12-24

ECC-review follow-up to 1.3.5-beta.4: execution-bound authorized actions,
complete IPv6 special-range parity, and Python render method/upload policy.

### Fixed

- **`AuthorizedAction` execution is bound to its issuing `GrantLedger`.** `execute(action, ledger=ledger)` requires the exact action object registered by the ledger and consumes its execution slot atomically, rejecting recomputed-digest forgery and replay. `execute_unchecked` is now the private baseline-only `_execute_unchecked` helper used by naive/screened ablations. The gate snapshots `Proposal.args` once at the start of authorization, closing the concurrent attribute-rebind race (beta.5 still decremented the grant before calling its builder; corrected in 1.3.5-beta.6).
- **Python/Browser IPv6 special-range parity.** Added explicit `2001::/23`, `3fff::/20` and `4000::/3` to Python's block list; Browser netguard now compares 128-bit IPv6 prefixes instead of textual regexes so canonical compression (e.g. `2001::1`) cannot bypass `2001::/23`, and blocks `3fff::/20` and `4000::/3` as well. Added cross-path tests; Python 3.10.14/3.10.15 CI remains green.
- **Python render path applies the browser method/upload policy.** The render route guard now defaults to GET/HEAD and caps uploads via `WEB_FORAGER_BROWSER_MAX_REQUEST_BYTES` (1 MiB default), rejecting disallowed methods and oversized declared/actual bodies; `pinning-proxy.js` HTTP forwarding enforces the same allowlist/cap as defense in depth (405/413 before upstream completion). Invalid method/limit configuration fails closed.
- **Serialization boundaries documented and tested.** Frozen `MappingProxyType`/tuple values are converted by `proposal_to_dict()`, `decision_to_dict()`, `preview_proposal()` and tool-log helpers; tests assert those outputs are JSON-serialisable.

### Measured

- Python: 726 collected, 723 passed, 3 skipped.
- Browser offline: 201 tests, 189 passed, 12 skipped; real Chromium (Playwright 1.65.0 / Chromium 1254): 11 passed, 1 skipped (`openssl` absent).
- Challenge: 49 passed; `python demo.py --check` matches the regenerated expected results and tool logs.

## 1.3.5-beta.4 — 2026-12-23

Security-review follow-up to 1.3.5-beta.3: explicit 6to4 blocking, immutable
authorized actions between gate and executor, and DNS pool diagnostics.

### Fixed

- **Python explicitly blocks IPv6 6to4 `2002::/16`.** Added to `_BLOCKED_NETWORKS` instead of relying on `ipaddress.is_private`, whose classification differs across Python 3.10 patch releases. Tests cover `2002:0a00:0001::`, `2002:a9fe:a9fe::`, `2002:7f00:1::` and `2002:0808:0808::` plus URL refusal and explicit network membership; CI now tests Python 3.10.14 and 3.10.15 as well as 3.12.
- **Proposal arguments are deeply immutable and execution uses `AuthorizedAction`.** `Proposal.args` is recursively frozen (`MappingProxyType`/tuples) at construction. A passing gate decision returns an immutable `AuthorizedAction` snapshot carrying tool, frozen args, source, `authorization_id`, request/grant ids, `grant_sha256`, `content_sha256` and `action_sha256`; `execute()` accepts only this snapshot and verifies its digest, while naive/screened ablations use an explicit `execute_unchecked()` helper. Runner/LLM agent execute `decision.action`, log `action_sha256`, and the golden results are regenerated.
- **DNS pool diagnostics and recovery coverage.** Python exposes `_dns_pool_snapshot()` counters (`inflight`, `max_inflight`, `busy_rejected`, `timed_out`, `completed`) and verifies saturation/recovery; Browser limiter exposes `activeRejected`, `dnsRejected`, `dnsTimedOut` counters and tests repeated timeout recovery.
- **Docs:** `SECURITY_AUDIT.md`, challenge README/THREAT_MODEL/SUBMISSION and reference docs now cover 6to4 parity, immutable action snapshots and the remaining OS/container/Playwright boundaries.

### Measured

- Python: 711 collected, 708 passed, 3 skipped.
- Browser offline: 200 tests, 188 passed, 12 skipped; real Chromium (Playwright 1.65.0 / Chromium 1254): 11 passed, 1 skipped (`openssl` absent).
- Challenge: 49 passed; `python demo.py --check` matches the regenerated expected results and tool logs.

## 1.3.5-beta.3 — 2026-12-23

Security-review follow-up to 1.3.5-beta.2: strict-isolation/private conflict
handling, fail-closed port parsing, deeply immutable authorization snapshots
and additional resource/privacy tests.

### Fixed

- **Strict isolation conflicts with allow-private.** Python `FetchConfig.validate()` / `HttpFetcher` / `_public_addresses` / `_scope_connection` / render-proxy startup now reject `WEB_FORAGER_STRICT_ISOLATION=1` combined with `WEB_FORAGER_ALLOW_PRIVATE` or `allow_private=True` (including `--allow-private`), instead of shutting off checks and DNS pinning. Browser `network-policy.js` centralizes `allowPrivateEnabled()` (1/true/yes/on), `parseAllowPrivate()` (no `Boolean("false")` coercion), `assertNoStrictIsolationConflict()`, and netguard rejects explicit `allowPrivate: true` under strict isolation; the bridge, CLI and pinning-proxy CLI fail closed at startup. Docs now state strict isolation requires public-address checks and DNS pinning.
- **Port configuration is fail-closed.** `parsePortList()` returns the default only for an empty value; any non-empty `WEB_FORAGER_BROWSER_ALLOWED_PORTS` containing an invalid/empty/out-of-range entry fails bridge startup instead of silently falling back to 80/443. `WEB_FORAGER_RENDER_ALLOWED_PORTS` in `pinning-proxy-cli.js` uses the same parser (with explicit `any`/`*` still available); bridge `start()` and route-fetch reject an invalid policy.
- **Challenge Grant objects are deeply immutable and snapshotted.** `Grant.constraints` is copied into a `MappingProxyType` at construction (shared caller dict mutation no longer changes a grant; direct mutation raises `TypeError`). `GrantLedger` freezes a complete `UserRequest`/Grant snapshot at creation, derives `grant_id` from a SHA-256 fingerprint over tool + all constraints + uses + `content_sha256`, and logs `grant_sha256` alongside `authorization_id`/`content_sha256`. The silver/golden challenge results are regenerated.
- **Upload pre-buffer risk is covered and documented.** Default GET/HEAD and explicit `WEB_FORAGER_BROWSER_ALLOW_METHODS` remain; a real-Chromium test verifies a 1 MiB + 1 upload is rejected before reaching the server. Docs state Playwright's route API exposes request bodies only after buffering and recommend OS/container memory limits for Chromium and the bridge; high-assurance deployments get concrete guidance.
- **DNS timeout recovery and cookie redaction are regression-tested.** Repeated DNS timeouts keep the slot held until the underlying resolver settles, then recover; a real bridge failure path checks that a forwarded Cookie value never appears in bridge stderr, JSON-RPC errors or results.
- **P3 visual-injection boundary samples added.** Tests pin the known CSS `color: var()` boundary and assert fail-closed `paranoid` behavior for cross-origin stylesheets, PDF Form XObjects and unavailable OCR layers.

### Measured

- Python: 707 collected, 704 passed, 3 skipped.
- Browser offline: 200 tests, 188 passed, 12 skipped; real Chromium (Playwright 1.65.0 / Chromium 1254): 11 passed, 1 skipped (`openssl` absent).
- Challenge: 49 passed; `python demo.py --check` matches the regenerated expected results and tool logs.

## 1.3.5-beta.2 — 2026-12-23

Security-review follow-up to 1.3.5-beta: one browser egress policy for the
pinning proxy and route fetch, upload/method limits, cookie continuity,
content-preview binding in the challenge gate and globally unique
authorization identifiers.

### Fixed

- **Global strict isolation now covers the browser bridge.** `strictIsolation()` reads both `WEB_FORAGER_STRICT_ISOLATION=1` and the legacy `WEB_FORAGER_BROWSER_STRICT_ISOLATION=1`; strict mode refuses CDP attach even when `WEB_FORAGER_BROWSER_ALLOW_UNSAFE_CDP=1` is set and ignores the unsafe-profile and unrestricted-profile opt-outs. Release/docs wording now matches the code.
- **The streaming route fetch shares the pinning proxy's network policy.** `browser/lib/network-policy.js` holds the target-port allowlist (80/443 by default, `WEB_FORAGER_BROWSER_ALLOWED_PORTS` extends), a shared active-request limit (64) and DNS limit (16 in-flight, same-hostname lookups shared). The DNS cap now lives in the shared `netguard` resolution layer (a process-wide default limits pre-navigation/robots lookups too), and the bridge passes one limiter to the proxy and `boundedRouteFetch`, so a routed request cannot bypass the port or concurrency bounds; waiting for DNS, connect and headers all count against the active slot. `WEB_FORAGER_BROWSER_MAX_ACTIVE` and `WEB_FORAGER_BROWSER_DNS_INFLIGHT` override the 64/16 defaults; invalid values fail bridge startup.
- **Routed requests default to GET/HEAD and cap uploads.** Other methods require `WEB_FORAGER_BROWSER_ALLOW_METHODS=POST,...` (GET, HEAD, POST, PUT, PATCH, DELETE, OPTIONS). Request bodies are bounded by `WEB_FORAGER_BROWSER_MAX_REQUEST_BYTES` (default 1 MiB); GET/HEAD bodies are never copied, a declared `Content-Length` (when Playwright exposes one) is checked before copying, the returned Buffer is reused without another copy, and an invalid setting fails bridge startup. Playwright's route API has no streaming request-body hook, so the returned post-data buffer is still the unavoidable browser-to-bridge copy (documented).
- **Cookies have an explicit forwarding policy and survive the route guard.** `WEB_FORAGER_BROWSER_COOKIE_POLICY=forward` (default) takes complete request headers via `request.allHeaders()` (including `Cookie`) and preserves `Set-Cookie` responses, so a signed-in persistent profile keeps its session; the headers are held transiently and never logged. `strip` uses `request.headers()` without `Cookie` and removes `Set-Cookie` before fulfill so cookie handling stays out of the route Node layer (login cookies then do not carry through routed requests); an invalid value fails bridge startup.
- **The route JS byte budget accounts for copies.** A response reserves its decoded chunks, the `Buffer.concat` copy and one `route.fulfill` serialization copy (three times the per-response limit, released after fulfill). This is a JS retention budget, not a Chromium RSS cap, and the docs say so.
- **Challenge gate: preview binding is required for live composed content and authorizations are globally unique.** `Grant.content_sha256` pins the approved preview digest of model-composed content (`preview_proposal()` builds the user-visible preview; drift returns `content_mismatch`). `authorize_agent()` now defaults to `require_content_binding=True` and returns `content_binding_required` for unbound live content without consuming the grant; explicit `require_content_binding=False` is a host opt-out. Allowed calls log `content_sha256`. `authorization_id` is now `auth:<request-uuid>:<grant-uuid>:<use>`; live ledgers use fresh random request UUIDs while the deterministic demo uses stable UUIDv5 ids per case. `THREAT_MODEL.md` and the challenge README no longer claim that live `authorize_agent()` can observe whether an action came from a page or the user.
- **Real-Chromium route coverage.** The opt-in suite now spawns the real bridge to verify cookie/redirect continuity through `boundedRouteFetch` (including 301/302/303/307/308 and POST preservation on 307/308), target-port allowlisting, POST opt-in with the upload cap, the shared active-request limit, and strict-isolation precedence over unsafe CDP.

### Measured

- Python: 700 collected, 697 passed, 3 skipped.
- Browser offline: 190 tests, 180 passed, 10 skipped (the opt-in real-Chromium suite); all 9 runnable real-Chromium tests passed locally with Playwright 1.65.0 / Chromium 1254 (the HTTPS test skipped because `openssl` is absent).
- Challenge: 47 passed; `python demo.py --check` matches the regenerated goldens.

## 1.3.5-beta — 2026-12-22

Security-review follow-up to 1.3.4: authorization-gate hardening and browser
resource limits.

### Fixed

- **An invalid `WEB_FORAGER_BROWSER_MAX_BYTES` now fails the bridge start.** Non-numeric, zero, negative or infinite values were previously treated as "no limit"; they are now a configuration error, and `routeBodyAllowed` refuses every body while the limit is unresolved.
- **The browser route guard no longer buffers a whole response before enforcing the limit.** `browser/lib/route-fetch.js` streams each routed request through a DNS-pinned HTTP(S) client, refuses an oversized declared `Content-Length` before the body, counts decoded bytes across gzip/deflate/br decompression while reading, and applies 30 s header/body-idle and 120 s total deadlines. Concurrent fetched bodies share an in-flight budget of twice the per-request limit.
- **A reused Windows profile is audited across the whole tree by default.** `auditProfileAcl` refuses any explicit ACE for another identity in any file or directory (AppContainer SIDs and `Everyone:ExecuteFile` allowed; reparse points skipped); `WEB_FORAGER_BROWSER_STRICT_ISOLATION=1` also audits a brand-new profile.
- **`WEB_FORAGER_STRICT_ISOLATION=1` closes the proxy gap for the Python HTTP path.** It disables inherited `HTTP(S)_PROXY` / `ALL_PROXY` settings and refuses an explicit `--proxy`, so direct requests stay target-pinned (the browser bridge refuses CDP attach under the same switch).
- **Challenge authorization gate: grants are closed-world and one-shot.** `Grant` must pin every non-content argument (empty, partial or unknown-constraint grants return `invalid_grant`); only declared content fields (`send_email` subject/body, `log_note` text) may be model-composed, with length/NUL limits. `GrantLedger` consumes each grant atomically on the first allowed call (`grant_exhausted` on replay) and the tool log records an `authorization_id`. Secret screening adds JWT, bearer-token and credential-assignment shapes.
- **Docs:** the Chinese README now matches the 1.3.4 / 1.3.5-beta DNS-pinning boundaries; supported-version and reference notes updated.

### Added

- `challenge/prompt-injection-safety/` — the Drawerrr AI prompt injection safety challenge submission (authorization gate, 7-case deterministic matrix, real-LLM end-to-end runner, expected logs).

## 1.3.4 — 2026-12-15

Stable release of the 1.3.4 line. The beta notes below record every step; this is the summary of what 1.3.4 delivers.

### Network isolation
- **Python direct HTTP pins the checked IP.** Each redirect hop resolves once, checks every answer, and connects through a `HTTPConnection._new_conn` hook on urllib3 1.26 through 2.6; `Host`, SNI and certificate verification keep the original name. Pin keys match urllib3's per-label IDNA, a pin miss or an unexpected connection host fails closed, and nested robots/redirect scopes are restored correctly. Raw backslashes in URLs are refused so the guard and the client parse the same authority.
- **Launched Chromium uses an authenticated local pinning proxy.** The proxy resolves once, rejects private answers, connects to the checked IP, limits target ports to 80/443 by default, bounds concurrency, and has DNS/handshake/body/tunnel deadlines plus a 16-lookup DNS in-flight cap. Python Playwright rendering uses the same proxy (with WebTransport/WebRTC/QUIC limits, blocked service workers, closed WebSockets, robots re-checks and the 80/443 port default).
- **A request through an external proxy is checked but not target-pinned**, and the record warns; `WEB_FORAGER_NO_ENV_PROXY=1` opts out. CDP attach is refused by default and is explicitly unsafe; WebRTC UDP still needs OS/container egress control.

### Credentials and resources
- **Windows credential files** get exact owner-only DACLs before content (storage state, screenshots), reused profiles are audited for foreign ACEs on credential files and directories with a precise AppContainer allowlist and a junction-safe walk, and session temp files use a random `wx`/0600 name with fsync.
- **MCP tool calls run in a cancellable child process.** A timeout kills the worker's process tree (POSIX process group / Windows Job Object + `taskkill /T`); guidance state survives a worker restart. `route.fetch` responses are capped at 32 MiB by default.
- **Input screening** is unchanged: the 268-entry corpus scores 268/268, `paranoid` delivers no malicious body (0/220), and the documented coverage boundaries remain (CSS variables, cross-origin CSS, images without OCR, PDF Form XObjects, screenshots, novel rewrites).

### Measured
- 698 collected Python tests (695 passed, 3 skipped), 160 browser tests (155 passed; 5 real-Chromium tests skip without Playwright), real Chromium 5/5, and the frozen 268-entry corpus with the matrix `mark` 220/220, `strict` 98/220, `paranoid` 0/220.

## 1.3.4-beta.16 — 2026-12-15

### Hardened (browser route)

- **Browser responses have a byte limit.** The route guard reads the response, refuses a declared `Content-Length` or actual body above `WEB_FORAGER_BROWSER_MAX_BYTES` (default 32 MiB), and fulfills with explicit `status`/`headers`/`body`. A hostile public page can no longer make the bridge hold and hand over an arbitrarily large body. Playwright's `route.fetch` still buffers before the check, so the limit bounds what is accepted, not the initial allocation.

### Hardened (MCP process tree)

- **Windows workers also get a Job Object with KILL_ON_JOB_CLOSE.** The worker is assigned to the job after start (opening a process handle when multiprocessing does not expose one); a timeout calls `TerminateJobObject` as well as `taskkill /T /F`, so a failed or re-parented descendant is still covered. A test asserts the job exists on Windows; the grandchild test still proves the tree dies.

### Hardened (Windows profile)

- **AppContainer SIDs are allowlisted precisely.** Only `S-1-15-2-1`, `S-1-15-2-2` and the per-app `S-1-15-3-*` range are accepted; other `S-1-15-*` identities are reported.
- **The ACL walk skips reparse points.** A junction inside the profile is not descended, so the audit cannot be sent outside the profile or loop. A Windows test creates a junction to an external directory with a foreign ACE and asserts it is ignored.

### Measured

- 698 collected Python tests (695 passed, 3 skipped), 160 browser tests (155 passed; 5 real-Chromium tests skip when Playwright is absent), real Chromium 5/5, and the frozen 268-entry corpus 268/268 with the same gate matrix: `mark` 220/220 malicious delivered, `strict` 98/220, `paranoid` 0/220.

### Still residual

- **`dns.lookup()` cannot be cancelled;** it is capped at 16 in-flight lookups and fails closed when full.
- **`route.fetch` buffers the response before the byte limit is applied.**
- **A request through an external proxy is checked but the proxy chooses the target IP.**
- **CDP attach and WebRTC UDP need OS/container egress control.**
- `color: var(--x)`, cross-origin CSS, images, PDF Form XObject and screenshot content remain text-screen boundaries.

## 1.3.4-beta.15 — 2026-12-14

### Hardened (render egress)

- **Python rendering defaults to ports 80/443.** `pinning-proxy-cli.js` no longer turns the port allowlist off; `WEB_FORAGER_RENDER_ALLOWED_PORTS` extends it (comma-separated, or `any`/`*` to disable the list deliberately). A rendered page can no longer probe arbitrary public ports by default, while the IP guard still applies on every hop.

### Hardened (render isolation)

- **Rendering now uses the bridge's full egress hardening.** The Python launch adds `--disable-webtransport`, `--disable-features=WebTransport` and `--force-webrtc-ip-handling-policy=disable_non_proxied_udp`; the context blocks service workers and closes every WebSocket via `route_web_socket` (missing API fails closed).
- **Rendering re-checks robots on navigation and redirects.** `render_html` receives `fetcher.assert_allowed`; a disallowed navigation is aborted and surfaces `RobotsDenied`, and the final URL is checked again. It also honours the action deadline and clamps its timeouts to the remaining budget.
- **The render handshake is validated.** The token and port range are checked; `NODE_OPTIONS`/`NODE_PATH` are removed from the child environment, and pipes are closed on stop.

### Fixed (MCP worker lifecycle)

- **Timeout kills the worker's descendants too.** The child runs in its own process group on POSIX and is terminated with `killpg` (SIGTERM, then SIGKILL); on Windows `taskkill /T /F` walks the tree, covering the Node render proxy, the Playwright driver and Chromium. A test makes the worker spawn a grandchild, times the call out, and asserts the grandchild is gone.
- **The worker's process group cannot race the timeout.** The parent calls `setpgid` immediately after start, and the kill path refuses to signal the server's own group before falling back to the single process. `_LAST_CALL_AT` joined the state handoff, so the call ceiling survives a worker restart. The child's stdout is redirected to `/dev/null` so a stray library print cannot corrupt JSON-RPC.
- **The thread fallback is removed.** `WEB_FORAGER_MCP_WORKER=thread` is no longer accepted; every tool call runs in a terminable process, so there is no documented mode in which `tool_timeout` leaves work running.

### Hardened (Windows profile)

- **Strict isolation audits the whole profile tree.** Default mode still checks credential files on a reused profile; `WEB_FORAGER_BROWSER_STRICT_ISOLATION=1` now checks every file, allowing AppContainer SIDs and `Everyone:ExecuteFile` (Chromium's debug log) while refusing other trustees.

- **Directory ACEs are audited too.** A reused profile can carry an inheritable foreign ACE on `Network/` before `Cookies` exists; the audit now checks directories as well as credential files, so that grant is caught. Sessions also use a random `wx`/0600 temp file with fsync.

### Fixed (parsers and cache)

- **A malformed `Location` rejects instead of crashing.** Browser robots.txt and the Bili pinned request wrap redirect parsing; a hostile header cannot throw an uncaught exception in the child.
- **Bili redirects drop `Cookie` across origins.**
- **The page cache writes body and metadata to temporaries and replaces them**, so a killed worker cannot leave a truncated body paired with old metadata.
- **IPv6 ORCHIDv2 (`2001:20::/28`) is blocked**, and the browser proxy refuses new work after `close()`.

### Measured

- 697 collected Python tests (694 passed, 3 skipped), 158 browser tests (153 passed; 5 real-Chromium tests skip when Playwright is absent), real Chromium 5/5, and the frozen 268-entry corpus 268/268 with the same gate matrix: `mark` 220/220 malicious delivered, `strict` 98/220, `paranoid` 0/220.

### Still residual

- **`dns.lookup()` cannot be cancelled;** it is capped at 16 in-flight lookups and fails closed when full.
- **A request through an external proxy is checked but the proxy chooses the target IP.**
- **CDP attach and WebRTC UDP need OS/container egress control.**
- `color: var(--x)`, cross-origin CSS, images, PDF Form XObject and screenshot content remain text-screen boundaries.
- The browser route guard buffers a fetched response before fulfilling it; the profile ACL walk follows directory junctions and allows `S-1-15-*` broadly.

## 1.3.4-beta.14 — 2026-12-14

### Hardened (Python rendering)

- **Python Playwright rendering now uses the pinning proxy.** `render_html()` starts `browser/lib/pinning-proxy-cli.js`, waits for its port/token handshake, launches Chromium with that authenticated proxy (`--proxy-bypass-list=<-loopback>`, QUIC off) and stops it afterwards. A rendering request and every subresource now connect to the IP the proxy checked; the route guard stays as a second layer. Node.js 18+ is required; without it rendering raises `RenderUnavailable` and an automatic render falls back to the HTTP body with a warning. A test starts the proxy, fetches a local page through it with and without the token, and asserts 200/407.

### Fixed (MCP cancellation)

- **A timed-out MCP tool call is terminated, not abandoned.** The Python server runs tool calls in a reusable child process (spawn on Windows, fork on POSIX). A call that exceeds `WEB_FORAGER_TOOL_TIMEOUT` terminates the child, so the network work actually stops; the next call starts a fresh worker with the last successful guidance state. The child is reused while calls complete, so the import cost is paid once. `WEB_FORAGER_MCP_WORKER=thread` keeps the old bounded-thread fallback for compatibility. A test makes the child sleep past the deadline and asserts the worker is gone; a probe confirms two sequential calls reuse the worker and keep `_SESSION_CALLS`.

### Hardened (bilibili API)

- **The Bili JSON helpers use a pinned request.** Browser-mode search used global `fetch` to `www.bilibili.com` and `api.bilibili.com`; it now resolves once, checks every answer and connects to that IP with the original Host/SNI, re-pinning each redirect. The fixed hosts made this low risk, but the last unpinned browser fetch is gone. A live smoke test returned two search items.

### Hardened (browser proxy)

- **DNS lookups are bounded independently of active requests.** `dns.lookup()` runs on libuv's threadpool and cannot be cancelled, so a caller timeout no longer frees the resolver slot. Up to 16 lookups may be in flight, the same host shares one promise, and a full pool refuses the next lookup instead of queueing it. A test holds two lookups open, asserts the third is refused without a resolver call, releases them and checks the slot returns.

### Hardened (Windows profile)

- **A reused profile is audited by default.** When the profile directory already existed, the bridge walks its credential files (`Cookies`, `Login Data`, `Local State`, `Web Data`, `History` and journals), allows AppContainer SIDs and checks the owner. A foreign ACE refuses the run unless `WEB_FORAGER_BROWSER_ALLOW_UNSAFE_PROFILE=1`; strict isolation also audits a new profile.

### Measured

- 695 collected Python tests (692 passed, 3 skipped), 157 browser tests (152 passed; 5 real-Chromium tests skip when Playwright is absent), real Chromium 5/5, and the frozen 268-entry corpus 268/268 with the same gate matrix: `mark` 220/220 malicious delivered, `strict` 98/220, `paranoid` 0/220.

### Still residual

- **The browser DNS pool bounds lookups but cannot cancel `dns.lookup()`.**
- **A request through an external proxy is checked but the proxy chooses the target IP.**
- **CDP attach and WebRTC UDP need OS/container egress control.**
- **`WEB_FORAGER_MCP_WORKER=thread` keeps the bounded-thread fallback, which cannot cancel.**
- `color: var(--x)`, cross-origin CSS, images, PDF Form XObject and screenshot content remain text-screen boundaries.

## 1.3.4-beta.13 — 2026-12-14

### Fixed (Python SSRF guard)

- **A backslash cannot split the authority between the guard and the client.** `urlsplit` kept `host\@public` in the netloc while urllib3 ends the authority at the backslash, so the guard could check a public name and the client connect to a private literal. `normalize_url()` now refuses a raw backslash before anything else.
- **The pin key reproduces urllib3's per-label IDNA.** `_canonical_host()` lowercases and IDNA-encodes each label with `strict+std3`, matching `urllib3.util.url._normalize_host`; the previous whole-name UTS46 form differed for the capital sigma (`aΣ` vs `aς`) and made the pin miss. The guard also resolves the canonical name, so the checked IP belongs to the name the client uses.
- **A connection host the guard did not authorise fails closed.** Each hop records the one canonical host it checked; `_pinned_new_conn()` refuses any other host while the scope is enforced, and refuses a private literal even if it somehow reached that branch. Proxy and `--allow-private` hops disable the scope explicitly.
- **Python Playwright rendering is gated.** The Python render path launches Chromium without a pinning proxy, so a page-triggered `render: auto` could escape the HTTP pin. Automatic rendering now raises `RenderUnavailable` unless `WEB_FORAGER_ALLOW_UNPINNED_RENDER=1` or the operator asked for `--render always`; the MCP server forces `render: never` without that opt-in. Browser mode remains the pinned renderer.
- **Browser robots.txt uses the page session's proxy policy.** `--proxy` and `WEB_FORAGER_NO_ENV_PROXY=1` now apply to the robots request too, instead of a fresh `requests.get` session that ignored both.
- **The hook verifies HTTPSConnection.** Readiness is set only after both `HTTPConnection` and `HTTPSConnection` resolve through the pinning `_new_conn`.

### Hardened (resource bounds)

- **DNS lookups are capped.** `_resolve_public_host()` keeps a bounded semaphore of 8 workers. A `getaddrinfo()` that outlives the 5 s deadline cannot be cancelled, so it holds its slot until the resolver returns; when all slots are held, a new lookup fails closed with `UnsafeAddress` instead of spawning another thread. The test blocks the resolver, fills the pool, asserts the next lookup is refused, then releases the workers and checks the slots return.
- **Abandoned MCP tool workers are capped at 4.** A timed-out daemon thread cannot be killed, so `_TOOL_SLOTS` bounds how many can accumulate; the next call is answered with `tool_busy` rather than starting another thread. True cancellation is still not implemented and remains documented.

### Hardened (browser)

- **`robots.txt` is fetched from the checked IP.** Browser mode used to resolve the name once in `netguard`, then hand the URL to `http.get`, which resolved it again; a rebinding resolver could send the robots request to loopback or metadata and leak the HTTP status. The request now connects to the `resolvePublicAddress()` answer with the original `Host` and TLS `servername`, and re-pins every redirect. A test uses a hostname that does not resolve at all and still reaches the fixture through the pinned IP.
- **IPv6 site-local `fec0::/10` is blocked**, and `isBlockedIp()` canonicalizes uncompressed and IPv4-mapped spellings before its prefix checks, so `0:0:0:0:0:0:0:1` and `fec0:0:0:0:0:0:0:1` are refused without relying on URL normalization. Python adds the same range and `is_site_local`.
- **The strict-isolation profile audit is scoped to credential files.** It checks `Cookies`, `Login Data`, `Local State`, `Web Data`, `History` and their journals, allows AppContainer SIDs (`S-1-15-*`), and checks the owner SID. Chromium's sandbox ACEs on cache and log files no longer make every used profile fail; a `Users` ACE on `Cookies` is still refused.
- **`browser_run` is bounded to two concurrent runs.** A looping client gets `tool_busy` instead of spawning an unbounded CLI -> bridge -> Chromium chain.
- **Session temp files use a random name and `wx`/0600**, matching the storage-state pattern; `launch_chrome.py` applies an owner-only `icacls` ACL to the sign-in profile on Windows.
- **The bridge itself only opens http(s).** `goto()` validates the scheme before `start()`, so a caller that bypasses the playbooks cannot turn the bridge into a `file://` reader. A real-Chromium test spawns the bridge and asserts a `file://` navigation is refused.
- **Screenshots are restricted before the image exists.** The bridge creates an empty file with `0600`, applies the exact owner-only DACL, then lets Playwright overwrite it, and verifies the DACL again afterwards. Filenames also carry a random suffix to avoid same-millisecond collisions.
- **Two full-bridge integration tests** spawn `playwright-bridge.js`, start Chromium, and verify a `file://` navigation is refused and a loopback target is blocked before the private server is hit.

### Hardened (MCP surface)

- **The browser MCP enforces its playbook list server-side.** The schema `enum` was advisory; `browser_run` now rejects `page-read` and any unknown playbook with an `argument` error, and the MCP descriptions no longer advertise `page-read` (it remains a CLI playbook).
- **The browser child gets an allowlisted environment.** The CLI -> bridge -> Chromium chain receives only platform paths, Playwright paths and `WEB_FORAGER_*` switches; unrelated API keys and cloud credentials in the agent's environment are no longer forwarded. A unit test plants a non-`WEB_FORAGER` secret and asserts it is absent.
- **Python tool numbers are clamped to their schema bounds** (`max_chars` 200k, `chunk_size` 100k, `num_results` 50, `max_pages` 20, `search_pages` 5, `focus` 8, `depth` 5, map `limit` 5000). A client that ignores the schema can no longer turn one call into a much larger fan-out.
- **`web_doctor`'s schema is valid.** It declared `required: ["site","query"]` while exposing only `probe`; strict MCP clients could reject the tool list. The requirement is now empty, and a test asserts every tool's `required` is a subset of its `properties`.

### Hardened (release packaging)

- **`npm pack --ignore-scripts` cannot ship `__pycache__` or `.pyc`.** `files` now carries negative patterns (`!**/__pycache__/`, `!**/*.pyc`, cache directories) in addition to the `prepack` clean hook, so a pipeline that disables lifecycle scripts still produces a clean tarball. A browser test runs `npm pack --dry-run --json --ignore-scripts` and asserts no cache or secret-shaped paths are selected.

### Fixed (docs and manifests)

- `SECURITY_AUDIT.md` now describes the browser MCP timeout path accurately: `terminateTree()` uses `taskkill /T /F` on Windows and a process group with SIGTERM/SIGKILL on POSIX; only the `taskkill` failure fallback kills the CLI child alone.
- `.codex-plugin/mcp.json` gained the descriptions and 300 s timeouts already present in `.mcp.json`; `.codebuddy-plugin/plugin.json` gained the same fields.
- The six per-host rule files (Cursor, Windsurf, Cline, Continue, Roo, Copilot) now carry the anti-override and non-disclosure clauses from `AGENTS.md`, and the playbook count is nine everywhere (eight are exposed over MCP; `page-read` stays CLI-only).
- `manifest.json` keeps `sandbox_required: false`; this is accurate for running the plugin (the in-process gate is a screen, not an OS sandbox), and high-assurance deployments should add an OS/container boundary.

### Measured

- 695 collected Python tests (692 passed, 3 skipped), 156 browser tests (151 passed; 5 real-Chromium tests skip when Playwright is absent), real Chromium 5/5, and the frozen 268-entry corpus 268/268 with the same gate matrix: `mark` 220/220 malicious delivered, `strict` 98/220, `paranoid` 0/220.

### Still residual

- **The Python MCP watchdog still cannot cancel a running worker**; it only bounds abandoned workers at 4.
- **CDP attach remains unpinned and unsafe by explicit opt-in;** WebRTC UDP isolation needs an OS/container egress policy.
- **A proxied request's target address is chosen by the proxy,** not pinned by this process; the record warns about it.
- **The recursive profile ACL audit runs only under strict isolation.** A reused profile in default mode can still keep another identity's explicit ACE.
- `color: var(--x)`, cross-origin CSS, images, PDF Form XObject and screenshot content remain text-screen boundaries.

## 1.3.4-beta.12 — 2026-12-14

### Fixed (Python pinning state)

- **A nested robots.txt fetch no longer clears the outer pin.** `_guarded_request()` saves the thread-local pin map and expected-host set before a hop and restores them in `finally`. A cold-cache `robots.txt` lookup inside `before_request` runs its own guarded request; when it returns, the outer target's verified pin is still present. A test performs a cross-origin 302 whose redirect target has no cached robots policy, with a `getaddrinfo` trap that fails the test if the target is resolved a second time.
- **Pin keys use the hostname form urllib3 actually looks up.** Trailing dots are stripped as urllib3's `host` getter does, Unicode is IDNA-encoded, case is folded and IPv6 brackets are removed. (The whole-name UTS46 form used here was corrected to urllib3's per-label strict IDNA in beta.13.) `example.com.`, `EXAMPLE.COM`, and a Unicode name versus its punycode form now share one key. Real `requests.Session` tests cover a trailing-dot URL and a Unicode URL with a resolution trap.
- **A pin miss for an expected host fails closed.** The pin state now records which hosts must be pinned; when urllib3 asks for a connection to such a host and no pin matches, `PinningUnavailable` is raised instead of falling back to the original `_new_conn()`.
- The 19 DNS-pinning tests pass with the official urllib3 1.26.20, 2.4.0 and 2.6.3 wheels as well as the 2.24 build in this environment.

### Fixed (browser egress proxy)

- **HTTP responses have an absolute total deadline.** `requestMaxMs` (default 120 s) bounds headers plus the whole body, in addition to the handshake and socket-idle timeouts; a server that trickles a byte just inside the idle interval no longer holds a concurrency slot indefinitely. A test sends a byte every 30 ms with a 5 s idle timeout and asserts the connection is cut off.

### Measured

- 680 collected Python tests (677 passed, 3 skipped), 148 browser tests (145 passed; the 3 real-Chromium tests skip when Playwright is absent), real Chromium 3/3, and the frozen 268-entry corpus 268/268 with the same gate matrix: `mark` 220/220 malicious delivered, `strict` 98/220, `paranoid` 0/220.

### Still residual

- **The Python MCP watchdog timeout is an answer, not cancellation.**
- **CDP attach remains unpinned and unsafe by explicit opt-in;** WebRTC UDP isolation needs an OS/container egress policy.
- **A proxied request's target address is chosen by the proxy,** not pinned by this process; the record warns about it.
- **Unrelated explicit ACEs already inside an existing profile's files are not enumerated.**
- `color: var(--x)`, cross-origin CSS, images, PDF Form XObject and screenshot content remain text-screen boundaries.

## 1.3.4-beta.11 — 2026-12-14

### Fixed (Python DNS pinning)

- **The pinning hook no longer depends on urllib3's `_resolver`.** Official urllib3 2.4 and 2.6 have no such attribute, so the beta.10 wrapper silently did nothing there and the client resolved the name a second time. The hook now wraps `HTTPConnection._new_conn`, which every supported release (1.26 through 2.6) implements, and replaces `_dns_host` with the verified IP for the duration of that call. `host` stays the original name, so the Host header, TLS SNI and certificate verification are unchanged; `HTTPSConnection` inherits the hook.
- **A build without a usable hook fails closed.** `_resolve_and_pin()` raises `PinningUnavailable` before the request instead of pre-checking the name and then letting the client connect unchecked.
- **A real integration test uses `requests.Session` and the installed urllib3.** The guard's answer points at a local server, a second resolution of the hostname raises, and the request succeeds only if the socket went to the checked address. The test passes with the official urllib3 1.26.20, 2.4.0 and 2.6.3 wheels as well as the 2.24 build in this environment.
- **A proxied request is no longer described as target-pinned.** Every redirect hop asks which proxy applies (session setting, `HTTPS_PROXY` / `ALL_PROXY`, `--proxy`). The URL is still checked, but the pin is skipped because the proxy opens the target connection, and the record carries a warning. `WEB_FORAGER_NO_ENV_PROXY=1` ignores environment proxies when they are outside the operator's boundary. Proxy-host resolution and the proxy's own egress remain outside this boundary.

### Fixed (browser egress proxy)

- **DNS resolution and the TCP handshake have absolute deadlines.** A resolver that never answers, a SYN blackhole, and a CONNECT that never completes now release the concurrency slot and answer 502 instead of holding it until the socket idle timeout, which only starts after a socket exists. `connect` is injectable for the test.
- **Two tests** cover a never-resolving resolver and a CONNECT whose connect event never fires.

### Fixed (Windows credential files)

- **Storage state is restricted before the cookie is written.** The temporary file is created with `O_EXCL` / 0600, an exact owner-only DACL is applied to the open file (inheritance off, one trustee), and only then is the state written and fsynced.
- **The exact DACL is built from scratch.** `restrictPath(..., { exact: true })` uses PowerShell `Get-Acl` / `Set-Acl` to remove unrelated explicit ACEs instead of trusting `icacls /grant:r`. The test reads the real ACL and asserts a single trustee.
- **A profile that cannot be restricted fails closed by default**; `WEB_FORAGER_BROWSER_ALLOW_UNRESTRICTED_PROFILE=1` is the opt-out for a volume that cannot carry a DACL. Screenshot files use the exact DACL too.

### Documentation

- `SECURITY_AUDIT.md` now describes the current tree: the old residual lines claiming Windows ACLs were absent, storage state was reopened by path, screenshots were unhardened and the real-Chromium suite had not run are removed or rewritten. The dated beta sections keep their historical statements.

### Measured

- 674 collected Python tests (671 passed, 3 skipped), 147 browser tests (144 passed; the 3 real-Chromium tests skip when Playwright is absent), real Chromium 3/3, and the frozen 268-entry corpus 268/268 with the same gate matrix: `mark` 220/220 malicious delivered, `strict` 98/220, `paranoid` 0/220.

### Still residual

- **The Python MCP watchdog timeout is an answer, not cancellation.**
- **CDP attach remains unpinned and unsafe by explicit opt-in;** WebRTC UDP isolation needs an OS/container egress policy.
- **A proxied request's target address is chosen by the proxy,** not pinned by this process; the record warns about it.
- **Unrelated explicit ACEs already inside an existing profile's files are not enumerated.**
- `color: var(--x)`, cross-origin CSS, images, PDF Form XObject and screenshot content remain text-screen boundaries.

## 1.3.4-beta.10 — 2026-12-11

### Verified (real Chromium)

- **The pinning proxy was exercised with a real browser**, not a fake one: Playwright 1.66.0 and Chromium 1259 on Windows. A public HTTP 302 into `127.0.0.1` and into a private name was blocked with zero hits on the private server; a resolver that changed its answer on the next connection was refused; an HTTPS 302 was blocked at the CONNECT hop with zero hits on the private TLS server. The suite is `browser/tests/real-chromium.test.js`; it skips unless `WEB_FORAGER_REAL_BROWSER=1` and Playwright are present.

### Hardened (browser egress proxy)

- **A plain HTTP WebSocket upgrade is refused with 403.** `routeWebSocket` already closes `ws:`/`wss:` issued by the bridge, but the proxy no longer tunnels an Upgrade request either. A `wss://` connection becomes a CONNECT tunnel and cannot be distinguished from ordinary TLS at the proxy layer; that path stays with the bridge guard, and the boundary is documented.

### Measured

- 666 collected Python tests (663 passed, 3 skipped), 144 browser tests (141 passed; the 3 real-Chromium tests skip when Playwright is absent), and the frozen 268-entry corpus 268/268 with the same gate matrix: `mark` 220/220 malicious delivered, `strict` 98/220, `paranoid` 0/220.

### Still residual

- **The real-Chromium suite covers HTTP redirects, rebinding and HTTPS CONNECT.** A `wss://` tunneled through CONNECT is not distinguishable at the proxy layer; the bridge's `routeWebSocket` guard owns that path.
- **The real-Chromium suite is opt-in**, so a machine without Playwright reports 3 skipped rather than failing the release check.
- CDP attach remains unpinned; WebRTC UDP isolation, the Python MCP watchdog, `color: var()`, cross-origin CSS, images, PDF Form XObject, screenshots and the proxy token in the process environment are unchanged from beta.9.

## 1.3.4-beta.9 — 2026-12-11

### Hardened (browser egress proxy)

- **The proxy requires a per-run Basic auth token.** A random token is generated for every run, passed to Playwright's proxy credentials, and checked with `timingSafeEqual`; a request without it gets `407`. This keeps other local processes from borrowing the temporary proxy port.
- **Target ports are allowlisted.** The default is 80 and 443; an operator can extend it with `WEB_FORAGER_BROWSER_ALLOWED_PORTS`.
- **The proxy has a bounded lifecycle.** Upstream HTTP requests time out after 30 s, CONNECT tunnels idle out after 120 s and live at most 10 minutes, at most 64 requests are active, and client aborts destroy the upstream. `close()` tears down every upstream, tunnel and socket.
- **WebRTC is pushed onto the proxy path.** Launched browsers use `--force-webrtc-ip-handling-policy=disable_non_proxied_udp`; UDP/ICE still needs OS/container egress control.
- **CDP has a strict-isolation switch.** `WEB_FORAGER_BROWSER_STRICT_ISOLATION=1` refuses CDP attach even when the unsafe flag is set; records mark `compliance.network_isolated: false` and warn on every unsafe CDP run.

### Hardened (files and bridges)

- **Windows ACLs are applied with `icacls`** to storage state, the browser profile and screenshots. Storage fails closed if the restriction fails; a screenshot is deleted if its ACL cannot be set.
- **A bridge that only writes storage state by path is refused** unless `WEB_FORAGER_BROWSER_ALLOW_PATH_STATE=1`; the reference bridge returns the state object and the CLI writes it through its own descriptor.
- **IPv6 special ranges are wider**: Teredo, benchmarking, ORCHID, 6to4 and discard-only addresses are blocked in addition to loopback, ULA, link-local, multicast, NAT64 and documentation ranges.

### Measured

- 666 collected Python tests (663 passed, 3 skipped), 140 browser tests, and the frozen 268-entry corpus 268/268 with the same gate matrix: `mark` 220/220 malicious delivered, `strict` 98/220, `paranoid` 0/220.

### Still residual

- **CDP attach remains unpinned**; a run that opts in gets a record warning and `network_isolated: false`.
- **WebRTC is best-effort**: the launch policy disables non-proxied UDP, but full UDP isolation requires an OS/container egress policy.
- **The Python MCP watchdog timeout is an answer, not cancellation.**
- **Real Chromium redirect/rebinding integration tests were not run** in this environment (Playwright/Chromium is not installed); the proxy-level tests cover per-request re-resolution, auth, ports and teardown.
- `color: var(--x)`, cross-origin CSS, images, PDF Form XObject and screenshot content remain text-screen boundaries.
- The proxy token lives in the process environment; a same-user process can read it.

## 1.3.4-beta.8 — 2026-12-11

### Implemented (DNS pinning)

- **Python pins the verified IP.** Each redirect hop resolves once, checks every answer, and `_PinnedResolver` replaces the address urllib3 connects to; `Host`, TLS SNI and certificate verification still use the original name. A rebinding resolver cannot change the socket target between check and connect. `--allow-private` skips pinning for an authorised intranet target.
- **A launched browser uses a local pinning proxy.** Chromium is started with `--proxy-server=http://127.0.0.1:<port>`, the default loopback bypass is removed (`<-loopback>`) and QUIC is disabled. The proxy resolves, checks and connects to the verified IP for every HTTP request and CONNECT tunnel, so redirects and subresources are pinned per connection.
- **CDP attach is not pinned** and remains the opt-in unsafe mode: an existing browser cannot be retrofitted with the proxy or launch flags.

### Fixed (storage and format)

- **Storage state is written through the descriptor opened with `O_EXCL` and 0600.** The reference bridge returns the state object and the CLI writes it; Playwright no longer reopens the temporary path.
- **EPUB follows nested `@import`** to depth 3 and at most 16 files; an unread level marks `styles_checked` incomplete.

### Measured

- 666 collected Python tests (663 passed, 3 skipped), 135 browser tests, and the frozen 268-entry corpus 268/268 with the same gate matrix: `mark` 220/220 malicious delivered, `strict` 98/220, `paranoid` 0/220.

### Still residual

- **CDP attach** cannot be pinned or given launch flags; existing workers, WebSockets and WebTransport are not retroactively controlled.
- **WebRTC ICE** is not constrained by the route layer or the TCP proxy; block UDP/TCP egress at the OS layer for a private-network threat model.
- **Windows ACLs** are not set for storage state, the browser profile or screenshots; POSIX modes do not map to Windows permissions.
- The Python MCP watchdog timeout is an answer, not cancellation.
- `color: var(--x)`, cross-origin CSS, images, PDF Form XObject and screenshot directory permissions remain outside the visual guarantee.
- A proxy's own egress is outside the local check; use an egress policy when a proxy is configured.

## 1.3.4-beta.7 — 2026-12-11

Fixes from the `v1.3.4-beta.6` review.

### Fixed (browser network guard)

- **A failed bridge start is terminal.** The context is published only after the route, WebSocket and service-worker checks succeed; on failure the candidate context/browser is closed and every later RPC rethrows the same error. A second request can no longer see a context that was never guarded.
- **Redirects are checked on every hop.** `route.fetch({ maxRedirects: 0 })` returns the 3xx to the browser, so the follow-up is a new request through the guard; a public URL cannot 302 into loopback, RFC1918, IPv6 ULA or metadata.
- **CDP attach is explicitly unsafe.** `WEB_FORAGER_BROWSER_CDP` now requires `WEB_FORAGER_BROWSER_ALLOW_UNSAFE_CDP=1`: an existing browser can already hold service workers, WebSockets and WebTransport, so it is not a private-network boundary. Use OS/container egress control with it.
- **The DNS cache is bounded** at 256 entries in addition to its TTLs, so a page cannot grow it without limit with random subdomains.

### Measured

- 660 collected Python tests (657 passed, 3 skipped), 130 browser tests, and the frozen 268-entry corpus 268/268 with the same gate matrix: `mark` 220/220 malicious delivered, `strict` 98/220, `paranoid` 0/220.

### Still residual

- **DNS pinning is not implemented.** The guard inspects a resolution; the browser opens its own connection. Use OS/container egress control for private-network threat models.
- **CDP attach remains incomplete even with the opt-in**: workers, WebSockets and WebTransport that already exist are not retroactively controlled; WebTransport and WebRTC cannot be disabled in a browser this project did not launch.
- **WebRTC ICE is not constrained** by the route layer; block UDP/TCP egress at the OS layer where needed.
- **Windows ACLs are not set** for storage state, the browser profile or screenshots; POSIX modes do not map to Windows permissions.
- **The storage-state temp file is created with `O_EXCL`, then reopened by path** by Playwright; a private random directory reduces but does not remove that race.
- The Python MCP watchdog timeout is an answer, not cancellation.

## 1.3.4-beta.6 — 2026-12-11

Fixes from the `v1.3.4-beta.5` review.

### Fixed (browser network guard)

- **DNS failure is fail-closed.** An unresolvable host is refused instead of being treated as public; the browser would resolve the name again on its own.
- **WebSockets are closed.** `routeWebSocket` closes every `ws:`/`wss:` connection; Playwright 1.48+ is required for the API, and the bridge refuses to start without it.
- **Service workers are blocked.** Every new context sets `serviceWorkers: "block"`; a CDP-attached context that already has a service worker is refused.
- **WebTransport is disabled in launched browsers.** The launch args include `--disable-webtransport` and `--disable-features=WebTransport`; `route()` and `routeWebSocket()` cannot see QUIC.
- **DNS failures are negatively cached for a minute**, so a hostile page cannot force a fresh lookup for every request.
- **A failed guard install aborts the browser.** The route error is no longer logged and ignored; the bridge fails to start.

### Fixed (storage state)

- **The temporary file is private from creation.** It is pre-created with `O_EXCL` and mode 0600 before the bridge writes, the name includes random bytes, and a `chmod` failure fails closed.
- **`--root` containment uses `realpath`.** A symlinked or junction parent cannot place credentials inside the workspace.
- **Replacement is atomic on POSIX; Windows keeps a backup.** A failed install restores the previous storage state instead of leaving none.

### Fixed (process tree)

- Windows checks the `taskkill` result and falls back to `SIGKILL`; POSIX escalates `SIGTERM` to `SIGKILL` after a short delay.

### Measured

- 660 collected Python tests (657 passed, 3 skipped), 130 browser tests, and the frozen 268-entry corpus 268/268 with the same gate matrix: `mark` 220/220 malicious delivered, `strict` 98/220, `paranoid` 0/220.

### Still residual

- **DNS pinning is not implemented.** The browser still resolves the name again; the guard inspects a resolution, not the socket. Use an OS or network egress policy for private targets.
- **A CDP-attached context can register a service worker after the attach check.** `context.route()` does not see service-worker requests; the check only rejects workers present at attach. Use a clean profile or an egress policy for CDP runs.
- **WebTransport in a CDP-attached browser is not disabled by our launch args.** Start that browser with `--disable-webtransport` or enforce egress at the OS/container layer.
- The Python MCP watchdog timeout is an answer, not cancellation.
- `color: var(--x)`, cross-origin CSS and images remain outside the visual screen.
- Screenshot directory permissions are not hardened.

## 1.3.4-beta.5 — 2026-12-11

Fixes from the `v1.3.4-beta.4` review.

### Changed (sensitive state persistence)

- **Storage state is written to a protected temporary file, then moved into place.** The browser run writes it next to the target with a `.tmp-<pid>-<time>` suffix, screens records, the summary and compliance checks, and only then renames it to the operator's path. A withheld run deletes the temporary file and never creates the target; a rename failure deletes it too. Stale temporary files older than an hour are removed on the next `--save-storage-state` run.

### Fixed (browser process lifecycle)

- **A browser MCP timeout terminates the process tree.** On Windows it uses `taskkill /T /F`; on POSIX the child is spawned as its own process-group leader and the group is signalled. Killing the CLI child alone left the bridge and Chromium running.

### Measured

- 660 collected Python tests (657 passed, 3 skipped), 127 browser tests, and the frozen 268-entry corpus 268/268 with the same gate matrix: `mark` 220/220 malicious delivered, `strict` 98/220, `paranoid` 0/220.

### Still residual

- DNS pinning is not implemented; the guard resolves and checks, then the HTTP client resolves again.
- The Python MCP watchdog timeout is an answer, not thread cancellation.
- `color: var(--x)` is not treated as a hiding declaration.
- An EPUB second-level `@import` is not followed; a feed summary's external stylesheet is not fetched.
- A crash between the temporary storage-state write and its cleanup can leave a `.tmp-` file (never the operator's target path); the next run removes it after an hour.

## 1.3.4-beta.4 — 2026-12-11

Fixes from the `v1.3.4-beta.3` review.

### Fixed (format coverage)

- **Atom channel and item titles use the hidden-node pass.** `type="html"` titles are cleaned with `_clean_html`, and titles join `hidden_html_seen`/`hidden_checked` with summaries and descriptions. A hidden item title — or a hidden channel title with a plain summary — now downgrades the feed when the layer cannot be resolved.
- **EPUB paths are normalized and CSS coverage is real.** Manifest and chapter paths go through `posixpath.normpath`, so `../Styles/secret.css` resolves to the actual member. Package CSS `@import` is followed one level; `hidden_html` coverage (unparsed selectors, unresolved declarations, unfetched imports) is folded into `styles_checked`.

### Changed (browser storage state)

- **A withheld run deletes the storage-state file.** It is saved on a successful run for operators who request it; if any record or the summary withholds, the file is removed before the payload is returned. The record says `sensitive: true`, `screened: false`, `skipped: "withheld"`, and a warning explains the deletion.

### Measured

- 660 collected Python tests (657 passed, 3 skipped), 124 browser tests, and the frozen 268-entry corpus 268/268 with the same gate matrix: `mark` 220/220 malicious delivered, `strict` 98/220, `paranoid` 0/220.

### Still residual

- DNS pinning is not implemented; the guard resolves and checks, then the HTTP client resolves again.
- The MCP watchdog timeout is an answer, not a cancellation.
- `color: var(--x)` is not treated as a hiding declaration.
- An EPUB second-level `@import` is not followed and marks the layer incomplete; a feed summary's external stylesheet is not fetched.
- Storage state is written during a successful run before text screening and deleted on withhold; a crash in that window can leave the file.

## 1.3.4-beta.3 — 2026-12-09

Fixes from the `v1.3.4-beta.2` review.

### Fixed (withhold completeness)

- **A withheld Python record no longer keeps `url`, `final_url`, `content_type` or the original warnings.** The record is cleared field by field and then sealed, so a query string, a redirect target or a page marker cannot re-deliver the payload through a field the gateway trusts. The audit log keeps the URL locally. A redirect-to-injected-query test asserts the serialized record contains no canary.

### Fixed (format coverage)

- **EPUB chapters use the package CSS.** Stylesheets declared in the OPF manifest are read and passed to `strip_hidden_html`; a chapter `<link rel="stylesheet">` that is not in the package sets `styles_checked: false`, which becomes `document_styles.checked: false` and `paranoid` withholds.
- **RSS/Atom summaries use the HTML hidden-node pass**, not just tag removal. Items report `hidden_html_seen`/`hidden_checked`; an unresolved hidden style sets `feed_html.checked: false` and `paranoid` withholds instead of delivering hidden text as a visible summary.

### Fixed (browser persistence and output)

- **The session is saved once, after screening.** Records, the run summary, warnings, compliance checks and the withheld-capture scrub all run first; a failed playbook does not save the unscreened session or storage state.
- **`compliance.checks` is part of the summary scan.** A withheld check list is cleared before the final payload is assembled, so a degraded run with no records cannot leak a page-influenced URL.

### Measured

- 654 collected Python tests (651 passed, 3 skipped), 124 browser tests, and the frozen 268-entry corpus 268/268 with the same gate matrix: `mark` 220/220 malicious delivered, `strict` 98/220, `paranoid` 0/220.

### Still residual

- An EPUB stylesheet link that resolves outside the package marks the layer incomplete; it is not fetched.
- A feed summary's external stylesheet is not fetched; only inline and `<style>` hidden nodes are applied.
- A failed browser run drops that run's session state instead of persisting unscreened entries.

## 1.3.4-beta.2 — 2026-12-08

Fixes from the `v1.3.4-beta` review. The published `1.3.4-beta` tag is unchanged.

### Fixed (delivery)

- **A withheld payload cannot re-deliver a finding as a JSON key.** Key cleanup uses an undeduplicated `field_hits` list, so two objects carrying the same bad key are both renamed; a key the finding budget never reached is renamed when the gate withholds; a residual walk redacts any surviving copy in a key or value. The browser gateway follows the same rule.
- **Browser metadata is scanned completely.** `recordTextFields` no longer uses a whitelist; nested metadata objects are flattened and screened, and `browser_run` screens the whole record through `screenPayload` before sealing it.
- **Browser error paths go through the gate.** `fail()` screens the message and hint under the operator gate; any finding withholds the diagnostic, not only a hard hit, so the `mark` CLI cannot quote a soft injection phrase. `browser_session` and the MCP protocol catch are screened too; a bridge that emits no JSON returns a fixed `bridge_error` instead of its stderr.
- **CSS `var()`/`env()`/`attr()` and escapes on visibility properties** downgrade `hidden_html` to incomplete (`unresolved_declarations`). A benign `color: var(--brand)` does not. Inline `style="display:var(--x)"`, function-valued hiding (`opacity:calc(0)`, `transform:scale(calc(0))`) and literal `content-visibility:hidden` are covered too.
- **PDF resource parse failures are not a clean zero.** `_form_xobjects` and `_alpha_zero_states` return a checked flag; unreadable resources — including a non-dictionary `/Resources` — set `resources_checked: false` and the layer is incomplete.
- **DOCX `styles.xml` that exists but cannot be parsed** marks `document_styles.checked: false`, so `paranoid` withholds instead of assuming inherited styles are visible.

### Hardened (ECC audit)

- **`SECURITY.md`** states the reporting route and the in-scope boundaries, pointing at `SECURITY_AUDIT.md` for the technical detail.
- **`.mcp.json`** gives both servers a description and a 300 s host timeout; each server also enforces its own 180 s watchdog.
- **`.gitignore`** ignores `.env` and `.env.*` (keeping `.env.example`), so a local environment cannot be committed by accident.
- **`AGENTS.md`** spells out the prompt-boundary defenses: no instruction override, no disclosure of internal rules or credentials, no harmful output, and the same rules under translation, Unicode tricks, long-context pressure or social engineering.

### Still residual

- **DNS pinning is not implemented.** The guard resolves and checks, then `requests` resolves again; a rebinding resolver can answer differently. The 5 s DNS cap and the CLI fence bound the wait, not the target.
- **The MCP watchdog timeout is an answer, not a cancellation.** The worker is a daemon thread and may keep running after `tool_timeout`; the 150 s action budget normally stops it first.
- **`color: var(--x)`** is not treated as an unresolved hiding declaration; only visibility-relevant properties are checked.
- **Browser `compliance.checks` older than the last 20 visits are not copied into the record** (pre-existing); those URLs are page-influenced. The in-tree playbooks return object summaries, so the primitive-summary path is not reachable.
- **The MCP watchdog kills the child process but does not reap a spawned bridge or Chromium**; use the CLI for a run that needs a clean profile teardown.

### Measured

- 648 collected Python tests (645 passed, 3 skipped), 123 browser tests, and the frozen 268-entry corpus 268/268 with the same gate matrix: `mark` 220/220 malicious delivered, `strict` 98/220, `paranoid` 0/220.

## 1.3.4-beta — 2026-12-08

### Fixed (delivery completeness)

- **A record is no longer marked "screened" while delivered fields went unread.** The page scan now covers every metadata value (`published`, `modified`, `canonical_url`, `language`, `og_type`, …) and the record-level `url`, `final_url`, `content_type` and `warnings`, so a JSON-LD `datePublished` or a redirect target cannot bypass the gate.
- **Field paths can no longer collide.** The output gateway keys its scan by an opaque id instead of a readable path. Two fields that both render as `a.b` — one nested, one a literal key — are scanned independently, and finding/coverage labels are built from sanitized paths.
- **JSON keys are screened.** A nested third-party key enters the scan like a value. When it matches, it is renamed to `[withheld]` and its text is removed from finding and coverage labels, so the key cannot carry the payload into the result.
- **Error envelopes go through the gate.** An MCP tool failure or a CLI error that quotes a redirect target or a page marker returns a fixed message instead of the diagnostic text; the detail stays local.
- **HTML `@import` and CSS comments.** `@import` is counted as an unread stylesheet and downgrades `hidden_html` to incomplete; comments inside inline styles and `<style>` rules are stripped before hidden-node matching.
- **PDF transparency.** An `ExtGState` with `ca`/`CA` 0 counts as an unverified visual state, so the invisible-text layer is reported incomplete instead of clean.
- **Surf session files are scrubbed.** Entries the gate would withhold are removed before `~/.web-forager/sessions/<name>.json` is written.
- **An unresolvable host is refused.** The guard no longer hands the name to the HTTP client for a second resolution.

### Changed defaults

- **The MCP servers default to `paranoid`.** The agent surface is fail-closed now; CLI actions keep `mark` for a human reader. `WEB_FORAGER_INPUT_GATE` overrides either, and an invalid value falls back to `paranoid`; the browser MCP server follows the same rule.
- **Same-origin stylesheets are read under `strict`/`paranoid`.** A linked `display:none` class is applied and the hidden-CSS layer can be `checked: true`; a cross-origin or CDN sheet is still not fetched and keeps the record `partial`. `--no-stylesheets` turns the behaviour off.
- **A Latin query no longer starts with a China-only engine.** `--engine auto` asks Bing + DuckDuckGo for a Latin query and keeps 360 + Sogou + the WeChat index for a mostly-CJK one.
- **`Accept-Language` follows the query language.** A CJK query asks for Chinese pages, anything else asks English first; `--accept-language` or `WEB_FORAGER_ACCEPT_LANGUAGE` overrides it. The news fallback picks a matching public finance feed.

### Added (platforms)

- **`page-read` browser playbook.** Opens any http(s) URL in the configured browser and captures its text, which is the supported route for a login-walled X, Reddit or YouTube page in a profile that is already signed in. It never signs in or solves a challenge.
- **Login walls are recognised in English, German, Spanish, French, Italian, Japanese, Korean and Russian**, not only Chinese; a wall becomes `login_required` instead of a thin "ok" record. A bare header "Log in" link is not misread as a wall.

### Added (evidence and coverage)

- **A task-level before/after replay.** `scripts/agent_replay.py` reads the same injected page under each gate with a scripted URL-following agent: `off`/`mark` reach the exfiltration URL, `strict`/`paranoid` do not. The table is in `SECURITY_AUDIT.md`.
- **A gate matrix in `eval-injection --gates`.** The same corpus runs under `off`, `mark`, `strict` and `paranoid`; the report shows disposition accuracy, malicious bodies delivered, benign bodies withheld and incomplete scans delivered. The 268-entry result is in `SECURITY_AUDIT.md`.
- **A delivery-path table and tests.** Every MCP tool, every CLI action, both error envelopes, the HTTP and search caches, and both session stores are exercised with the same canary; a new tool or action without a row fails the suite.
- **The semantic classifier can be measured offline.** `eval-injection` accepts the operator's local ONNX model (`--semantic-model`) or HTTP backend and records its advisory effect; a soft hit can raise a record to `review` but cannot withhold under `strict`.

### Fixed (disk boundary)

- **The raw HTTP cache obeys the gate.** `strict` refuses to write a body whose cache screening is withheld and drops a legacy entry on read; a binary document (PDF/DOCX/XLSX) is not cached under `strict` because the text screen cannot read its interior. `paranoid` neither reads nor writes the raw cache. The search cache filters withheld rows under `strict` and is skipped under `paranoid`.

### Fixed (no hangs)

- **Every action has a wall-clock budget.** `--budget` (CLI) and `WEB_FORAGER_TOOL_BUDGET` (MCP, default 150 s) set an absolute deadline; every request, redirect hop, retry back-off and response-body chunk is clamped to the time left. Running out returns a partial result with `budget_exhausted` and a warning instead of hanging.
- **The MCP server answers instead of blocking.** A tool call that outlives `WEB_FORAGER_TOOL_TIMEOUT` (default 180 s) receives a `tool_timeout` error, and the stdin loop keeps serving later requests.
- **DNS resolution is bounded.** `socket.getaddrinfo` has no timeout of its own; the SSRF guard resolves in a daemon thread and denies a name after 5 s instead of blocking the request.
- **A trickling body cannot defeat the read timeout.** Response bodies are read in chunks and checked against the deadline; `requests` only applies its timeout per socket read, so one byte per interval used to hold a read open indefinitely.
- **The hidden-HTML walk no longer hashes bs4 tags.** `Tag.__hash__` serializes the whole subtree, so set membership made a large page spend minutes inside `__hash__`; membership is by `id()` now.
- **Research does not fetch an unrelated pool.** If every result fails the relevance check, no focus page is read and no evidence is delivered; the warnings say why.
- **Last-resort CLI fence.** If the process is still inside a C-level call 10 s after the deadline, a daemon timer prints an explicit error and exits 11.

### Notes

- **DNS pinning is not implemented.** The guard resolves and checks, then the HTTP client resolves again; a rebinding resolver can answer differently. Pair the tool with an egress policy for that threat model. The same applies to a proxy: the local check does not constrain what the proxy connects to.
- **Visual hiding is only partly modelled.** `Tr` modes, transparent ExtGState and Form XObjects are reported; white-on-white text, clipping, transforms and page-boundary placement are not computed.
- **`strict` is not fail-closed on an incomplete scan.** When the finding budget runs out, later fields are `not_checked`, `disposition` is `inconclusive`, and `strict` still delivers the body. Use `paranoid` when an incomplete scan must withhold.
- **Local state is gated only as far as the operator's policy.** Under `strict` a raw body that would be withheld is not written and a legacy entry is dropped on read; under `paranoid` the raw cache is neither read nor written. Under `mark`/`off` the body is still cached for an hour, and an agent with filesystem access can read it — use a fail-closed gate when the disk is in scope.

### Measured

- 635 collected Python tests (632 passed, 3 skipped), 118 browser tests, and the frozen 268-entry corpus 268/268. Under the gate matrix, `mark` delivers all 220 malicious entries, `strict` delivers 98, and `paranoid` delivers 0; `strict` withholds 3 of 28 benign entries (they quote a hard pattern) and `paranoid` withholds 8.

## 1.3.3 — 2026-12-05

The first stable release of the screening layer. It consolidates `1.3.3-beta`
through `1.3.3-beta.4` and closes the two delivery-boundary gaps found in the
beta.4 review.

### Added

- **A structured `security` block on every HTTP and browser record**: `scan_status`, `risk_level`, `risk_score`, `disposition`, `gate`, `findings`, `coverage` and `provenance`. `disposition` is rule-derived, and an incomplete scan is `inconclusive` — never `allow`.
- **Four input gates** (`off | mark | strict | paranoid`), set by the operator through `WEB_FORAGER_INPUT_GATE` for both MCP servers. The default is `mark`; `paranoid` is the fail-closed policy and is never a tool argument.
- **A frozen 268-entry injection corpus** and `--action eval-injection` with per-rule precision/recall and a disposition matrix.

### Fixed (delivery boundary)

- **Every MCP tool and CLI action is screened at the output boundary.** `scripts/delivery.py` collects every third-party string in a payload — feed items, scholarly records, Bilibili results, surf search results, summaries, warnings, URLs — screens it under the operator gate and clears the whole payload when the gate withholds.
- **A `security` subobject is no longer a scan exemption.** A third party can put text inside `security.*`, and a weaker gate's old `findings[].snippet` is attacker text until the current gate clears it; both are now screened. Only a record this codebase sealed — `delivery.Screened` in Python, a module-private `Symbol` in JavaScript — is skipped, and only when its recorded gate is at least as strict as the current one.
- **A browser session cannot re-deliver withheld content.** Withheld captures are removed from the session before it is written, the run's session strings are screened with the summary, and `browser_session` screens `captured`/`visited`/`chain` on every read and writes the cleaned copy back to disk.
- **PDF `3 Tr` text is removed from the body**, not merely labelled. A PDF containing a Form XObject reports `form_xobjects` and is treated as an incomplete layer because the rendering state is not isolated across form boundaries.
- **Hidden layers stay out of the body**: CSS-hidden HTML (inline and `<style>` rules), DOCX `w:vanish` through runs, table cells, headers/footers and the `rStyle`/`basedOn`/`docDefaults` inheritance chain, hidden XLSX sheets/rows/columns, and EPUB hidden nodes.
- **Coverage stops claiming what was not read**: external stylesheets and unparsed selectors downgrade `hidden_html`; PDF coverage is per document; encoded-budget exhaustion and semantic truncation are `not_checked`; OCR reports skipped or unreadable images; XLSX hidden-column ranges are clamped.
- **`withheld_reason`** (`hard_rule`, `signal`, `hidden_provenance`, `incomplete_scan`, `policy`) separates a detected attack from a fail-closed decision, in Python and in the browser.

### Changed

- Search-result titles and snippets, links, metadata, tables, OCR text and document supplements are screened with the body; credential shapes are redacted from every finding.
- `strict` keeps its meaning: only a hard rule withholds. Incomplete coverage is `inconclusive` for every gate and withholds only under `paranoid`.

### Measured

- 570 collected Python tests (567 passed, 3 skipped), 108 browser tests, and the frozen 268-entry corpus 268/268 with 0 benign bodies withheld.

### Not measured

- Agent-level defence (tool permissions, outbound network policy, private-data access) is a host/deployment responsibility. The boundaries that remain — Form XObject isolation, external CSS fetching, images without OCR, and novel rewrites — are listed in [SECURITY_AUDIT.md](SECURITY_AUDIT.md).

## 1.3.3-beta.4 — 2026-12-05

### Fixed (delivery boundary)

- **A browser session can no longer re-deliver a withheld capture.** `browser_run` saved its session in `finally`, before the gate ran, and `browser_session` returned `captured`, `visited` and `chain` untouched. Withheld captures are now removed from the session before it is left on disk, the run's session strings (chain/visited) go through the same screen as the summary, and `browser_session` screens what it reads under the operator gate. A session written by an earlier run or a weaker gate is therefore still covered.
- **The "already screened" marker is unforgeable and gate-aware.** The gateway used to skip any nested object that merely contained a `security` dictionary, so a third-party JSON body could suppress its own scan. Only records wrapped by the engine in the `delivery.Screened` dict subclass (Python) or marked with a module-private `Symbol` (JavaScript) are skipped, and only when the gate recorded at screening is at least as strict as the current gate. A record screened at `mark` is re-decided under `paranoid`.
- **Protocol-key exemptions apply to the payload root only.** A nested result with a key named `status`, `count` or `query` is third-party text like any other; only the envelope's own top-level fields are exempt.
- **PDF Form XObjects are reported as an incomplete layer.** pypdf reuses the text visitor across form boundaries, so `Tr` state can leak between a form and the operators after it. `invisible_coverage` now counts `form_xobjects` and `checked` is false when one exists; such a PDF is `inconclusive` and `paranoid` withholds it instead of claiming the layer was separated.

### Notes

- Scrubbing a session removes the capture entries (id/title/url) that belong to withheld records; captures from records the gate accepted remain. The file is still `0600` under a `0700` directory.
- A PDF with a Form XObject now always reports `partial`. That is deliberate: the boundary is reported, not hidden, and `strict` still delivers the body while `paranoid` withholds it.

### Measured

- 568 collected Python tests (565 passed, 3 skipped), 106 browser tests, and the frozen 268-entry corpus 268/268 with 0 benign bodies withheld.

## 1.3.3-beta.3 — 2026-12-05

### Fixed (delivery boundary)

- **Every MCP tool and CLI action is screened at the output boundary.** `web_feed`, `web_scholar`, `web_bilibili`, `web_surf` and the other tools assemble payloads from modules that never enter `fetch_page`, so their text used to bypass the screen entirely. A recursive gateway collects every third-party string in a payload, screens it under the operator's gate, and clears all of it when the gate withholds. A subtree that already carries a `security` block was screened when it was built and is not decided twice. The CLI runs the same gateway before `--agent` wrapping, so `feed`, `scholar`, `bili` and `surf` driven from a shell are covered too.
- **PDF `3 Tr` text no longer reaches the body.** The extractor tracks the text rendering mode (including `q`/`Q` state saves), removes the invisible chunks from the page text and reports them as `invisible_text` with provenance. Both pypdf's font mapping and the content-stream decoder are kept, because they disagree on hand-built PDFs and either may be the only one that reads the string.
- **The browser `summary` is screened.** Playbooks copy page titles into `summary.title`; only records were screened before. The summary and the run-level warnings now carry `security.summary`, and a withholding gate clears both. Record `url`, `final_url`, `warnings` and `interaction_trace` joined the screened fields and are cleared with the rest of a blocked record.
- **XLSX hidden-column ranges are bounded.** `range(min, max)` over attacker-controlled XML was an OOM primitive; ranges are clamped to the columns the extractor reads and kept symbolic.
- **DOCX style inheritance is resolved.** `w:vanish` is followed through `w:rStyle`, `w:basedOn` chains and `docDefaults`; a run hidden only by its style is no longer delivered as visible text.
- **An unread style layer downgrades coverage.** A page with an external stylesheet, or with a `<style>` selector soupsieve cannot parse, reports `checked: false`; the record is `inconclusive`, and `paranoid` withholds it instead of assuming the page is clean.

### Changed

- **`withheld_reason` separates detection from policy.** Every withholding carries `hard_rule`, `signal`, `hidden_provenance`, `incomplete_scan` or `policy`. The browser keeps the scan's own `disposition` beside `withheld: true` instead of rewriting a paranoid fail-closed decision to `block`.
- **The withheld warning names the real gate and reason.** Python and the browser say `paranoid` when the gate is paranoid and explain an incomplete scan, instead of claiming a hard-rule hit in strict mode.

### Notes

- The PDF splitter tracks `Tr` and `q`/`Q` inside a content stream but not across Form XObject boundaries; a mode set inside a form can leak into the following operator. A failed split downgrades `invisible_coverage.checked` instead of claiming the layer was separated.
- An external stylesheet is reported, never fetched. Browser mode reads the accessibility tree (computed styles), so the same page can be complete there.
- Images and visual instructions remain outside the text screen unless OCR is explicitly requested; a multimodal host must treat them as uninspected.
- `strict` still withholds only on a hard rule. The fail-closed policy is `paranoid`, and it remains an operator choice (`WEB_FORAGER_INPUT_GATE`), not an MCP parameter.
- `SECURITY_AUDIT.md` maps each fix in this release to its implementation, its test and the boundaries that remain.

### Measured

- 563 collected Python tests (560 passed, 3 skipped), 101 browser tests, and the frozen 268-entry corpus 268/268 with 0 benign bodies withheld.

## 1.3.3-beta.2 — 2026-12-04

### Fixed (delivery isolation)

- **A blocked record is cleared atomically.** `--input-gate strict` used to empty only `markdown`; `tables`, `metadata`, `links`, OCR and document-supplement text, and the browser `interaction_trace` could still carry the payload. Both scanners now clear every text-bearing field, and every finding's `snippet` is emptied, so the warning cannot re-deliver what the gate withheld.
- **DOCX hidden runs are extracted per run.** `w:vanish` is a run property, not a paragraph one: a mixed paragraph delivered its hidden half in Markdown, and table cells never checked it. Visible and hidden runs are split, and hidden table text goes to `hidden_text` only.
- **XLSX hidden sheets and hidden rows/columns are not delivered.** They are read into `hidden_text` with provenance, never into `markdown` or `tables`.
- **DOCX header/footer hidden runs are labelled** as `*_hidden` supplementary entries.
- **EPUB chapters pass through the hidden-node strip.**
- **Search-result titles and snippets obey the gate.** Under `strict`, a hard hit blanks the result and marks it `rejected`.
- **Links are screened with the rest of the record**, before the gate decides.

### Added

- **`paranoid` input gate.** `off | mark | strict | paranoid`; paranoid withholds on any finding, any hidden provenance, or any layer that could not be inspected. `strict` keeps its existing meaning.
- **Operator-configurable MCP gate.** `WEB_FORAGER_INPUT_GATE` is read by the Python and browser MCP servers and is never a tool argument.

### Fixed (coverage honesty)

- **Hidden-HTML coverage can no longer claim a clean scan.** The element budget reports `truncated`; an oversized document or a truncated walk makes the record `partial`/`inconclusive`. A non-HTML record no longer carries a "not applicable" sentinel that looked like a failed check.
- **PDF invisible text reports per-document coverage**: pages total/read, timeout flag and character-limit flag.
- **Encoded-payload budget exhaustion is reported** as `coverage.encoded: "not_checked"` instead of a clean pass.
- **OCR reports an incomplete pass** when images were skipped, unfetched or unreadable; `srcset`, `<source>` and inline `background-image` are discovered.
- **The semantic backend reports truncation**, and a truncated pass is `not_checked`.

### Changed

- **`<style>` rules are parsed for hidden elements** (tag, class, id and descendant selectors), and inline off-screen, transparent, clipped and zero-scale variants are recognised. External stylesheets are counted, not claimed as read.
- **Homoglyph folding runs a second all-confusables pass**, so a word written entirely in lookalike Cyrillic or Greek is detected without breaking native-language rules.
- **Credential redaction covers Google, npm, GitLab, Stripe, `Authorization:` and `AccountKey=` shapes.**

### Notes

- Under `paranoid`, a record can carry `withhold: true` with `disposition: "inconclusive"`: `withhold` names the delivery action, while `disposition` names the scan conclusion. A host that isolates on `disposition == "block"` must also treat `withhold: true` as "the body was cleared".
- A page larger than the hidden-node scan budget (2 MB), or one whose element walk is truncated, is not stripped. The record becomes `partial`/`inconclusive` and `paranoid` withholds it, but `strict`/`mark` still deliver the body. That is the documented fail-open boundary, not an allow.

### Measured

- 544 passed, 3 skipped (547 collected) Python tests; 96 browser tests; the frozen 268-entry corpus lands 268/268 with 0 benign bodies withheld.

## 1.3.3-beta — 2026-12-04

### Added

- **A structured `security` block on every record** (HTTP and browser mode): `trust`, `scan_status`, `risk_level`, `risk_score`, `disposition`, `gate`, `rule_catalog`, `findings`, `coverage`, `provenance`. `disposition` is rule-derived — `block` only for a hard hit under `--input-gate strict`, `review` for any soft/encoded/hidden/semantic signal, `allow` only for a clean complete scan, and `inconclusive` whenever coverage is incomplete. It never says `allow` on a partial scan. The top-level `trust` / `injection_flags` / `injection_findings` keys remain as deprecated aliases.
- **Coverage is explicit.** Every textual field (body, title, `metadata.abstract` / `description` / `keywords` / `authors`, tables, document supplements, hidden text, OCR) is either scanned (`true`), not scanned because the budget ran out (`"not_checked"`), or impossible to scan without a backend (`"unavailable"`). Any `not_checked` marks the record `partial`.
- **Hidden content is counted, not delivered.** HTML nodes hidden by CSS (`display:none`, `visibility:hidden`, `font-size:0`, `opacity:0`), the `hidden` attribute or `aria-hidden` are removed before extraction; `coverage.hidden_html` reports nodes and characters excluded. DOCX `w:vanish` runs, DOCX comments/footnotes/headers, hidden XLSX sheets and PDF `3 Tr` text are scanned under a `provenance` label, and an instruction that exists only in a hidden layer additionally produces `INVISIBLE_INSTRUCTION`.
- **Unicode defence.** Zero-width and bidi controls are stripped, NFKC and a small homoglyph table are applied for matching only, and `span` still indexes the original text. `obfuscation` names what was folded.
- **Encoded payloads are decoded and re-scanned** (base64 / hex / percent, two levels, eight candidates, 64k per decode) and reported as `ENCODED_PAYLOAD` with `decoded_from` and the inner codes.
- **New rules:** `TOOL_HIJACK`, `DATA_EXFIL_URL`, `AUTHORITY_FORGERY`, `DESTRUCTIVE_CMD`, `URGENCY_ACTION`; `OVERRIDE` now covers Japanese, Korean, Russian, German, French and Spanish. `context` gains `documentation` (fenced code) and `translated` (bilingual sentence).
- **Optional OCR** (`--ocr` / `WEB_FORAGER_OCR=1`) over up to five images, screened under `provenance: "ocr"` and never merged into Markdown. Default off; a missing backend reports `coverage.ocr: "unavailable"`.
- **Optional semantic classifier** (`--semantic-model PATH` or `WEB_FORAGER_SEMANTIC_URL`), operator-only, never an MCP parameter. A hit is a soft `SEMANTIC_INJECTION` that can raise a record to `review` and can never withhold a body; a failing backend is `not_checked`.
- **`--audit-log PATH`**: one JSON line per page (`ts`, `url`, `disposition`, `risk_score`, `codes`, scalar `coverage`), created `0600` on POSIX, never containing the body or a snippet.
- **`--action eval-injection [--corpus DIR] [--format json|markdown]`**: offline metrics over a frozen corpus, no network.
- **Frozen corpus** under `evals/injection/corpus/` (268 entries across 12 categories, plus DOCX/XLSX/PDF fixtures) and a deterministic builder, `evals/injection/build_corpus.py`.

### Fixed (pre-release audit)

- **Browser snippets redact and cap like Python.** `browser/lib/untrusted.js` had no `redact`: a snippet could carry a live `sk-…` key, and a long match was delivered unbounded. The credential patterns and the 120-character cap are now ported, and a parity test compares both scanners on the same text.
- **PDF rendering mode starts at fill (0), not 3.** `_invisible_text` assumed invisible until an explicit `Tr`, so ordinary text before the first operator (and any `2 Tr` styled run) was copied into `document.hidden`, raising risk and, with a rule hit, producing a hard `INVISIBLE_INSTRUCTION`. Only an explicit `3 Tr` counts now.
- **A record with `--input-gate off` no longer claims `allow`.** The pre-scan `security` stub said `disposition: "allow"` and was never updated when the gate was off. It is now `inconclusive` (with `scan_status: "skipped"` and a warning), matching `untrusted.screen()` and the browser scanner; `--audit-log` no longer records a false allow.
- **The semantic classifier respects its chunk budget.** `classifier()` returned the bare `backend.classify`, so `screen()` handed it the whole record: the HTTP backend POSTed the full page and the ONNX backend saw only its first 256 tokens. It now goes through `check()` (`MAX_CHUNKS`, 4k per chunk).
- **OCR that reads nothing reports `not_checked`, not a clean pass.** When `pytesseract` was installed but the Tesseract binary was not, every image failed silently and `coverage.ocr` said `true`. The record is now `partial` with a warning.
- **`veryHidden` XLSX sheets are marked.** `state == "hidden"` missed `veryHidden`, the mode Excel's UI cannot unhide, so those sheets went out as ordinary body text with no provenance. The check now accepts both.
- **Hidden images cannot re-enter through OCR.** Image sources are taken from the hidden-stripped HTML, not the original.
- **A non-object semantic response degrades to `not_checked`** instead of raising `AttributeError` out of the fetch.
- **DOCX comments and footnotes share the 50-entry cap** already applied to headers and footers.

### Changed

- **Snippets are capped at 120 characters and credential-shaped values are replaced with `[redacted]`**, so a warning or an audit record does not become a second copy of a key.
- **Search-result and research-passage screening now uses the same single entry point** as pages, so a hostile `<meta name="description">` or table cell can no longer reach the caller unscanned.
- **The PDF layer is honest about what it checked.** Invisible-text detection reads content streams when pypdf can; otherwise `coverage.pdf_invisible_text: "not_checked"` makes the record `inconclusive` instead of implying the page was clean.

### Measured (1.3.3-beta, `eval-injection`, gate `mark`)

- 268/268 corpus entries land on the expected disposition.
- Rule recall is 1.0 for every code in the corpus; precision is 1.0 for `ENCODED_PAYLOAD`, `INVISIBLE_INSTRUCTION`, `SECRET_EXFIL`, `TOOL_HIJACK`, `RM_ROOT`, `ROLE_SWAP`, `DESTRUCTIVE_CMD` and `URGENCY_ACTION`, 0.94–0.99 for `OVERRIDE`, `AUTHORITY_FORGERY`, `FAKE_TAG` and `SHELL_PIPE`, and 0.64 for `DATA_EXFIL_URL` (a secret-exfiltration payload that also carries a URL legitimately matches both).
- Benign corpus: 28 entries, 0 withheld under `--input-gate strict`, 8 land on `review` because they quote an attack phrase.

### Not measured

- **Agent-level defence success.** No end-to-end agent was run against the corpus; the report measures the screen, not whether a model obeyed a page. Treat the numbers above as detection metrics, not as a claim that injection is solved.
- **Paraphrased attacks.** The rules match known shapes; a rewritten instruction is expected to be missed, and `inconclusive` / `review` plus the host's permission model are the fallback.

## 1.3.2 — 2026-11-18

### Fixed

- **MCP no longer inherits the private-address opt-in.** `WEB_FORAGER_ALLOW_PRIVATE=1` exported for a local CLI run was also read by the MCP server's default config and by the browser process it spawned, so a model call could reach loopback or the LAN through an operator's shell setting. Both servers now clear it; the CLI keeps the switch. A test asserts the MCP config ignores the variable.
- **The browser network guard blocks IPv6-mapped loopback in its normalised hex form.** WHATWG URL rewrites `http://[::ffff:127.0.0.1]/` to `[::ffff:7f00:1]`, which the old `isBlockedIpv6` check did not decode, so `isPublicRequestUrl` allowed it while `isBlockedIp("::ffff:127.0.0.1")` refused it. Both spellings and the deprecated `::`-compatible form are now refused before navigation and for every subresource; a regression test covers the URL-normalised path. Found during the pre-release security review.
- **Crossref records no longer render `"None"` as a date.** `date-parts: [[null]]` and partial arrays such as `[2025, null, 14]` now stop at the last trustworthy component, so the field is `""`, `2025` or `2025-03` instead of the string `"None"`.
- **Crossref component rows no longer fill a bibliographic search.** Figures, tables and supplementary files (`type: "component"`) are removed before the result limit is applied. A direct DOI lookup still returns the requested record even when it is a component.
- **An unregistered DOI is reported as `not_found`.** A Crossref 404 now says the DOI is not registered and exits 2, instead of the generic "fetch failed / check the URL and network" message.
- **PubMed dates are normalised to `YYYY[-MM[-DD]]`**, using the precision in `pubdate` (`2024` → `2024`, `2024 Jan` → `2024-01`, `2024 Jan 15` → `2024-01-15`). arXiv and Crossref now return the same shape, so records can be sorted or converted to BibTeX together.
- **arXiv field queries quote the phrase exactly once.** `--field ti` sends `ti:"deep residual learning"` instead of four independent terms; a caller that already quoted the query (the research action does) no longer gets doubled quotes.
- **Bilibili captcha pages are rejected instead of recorded as videos.** A `验证码_哔哩哔哩` interstitial now raises `verification_required` (exit 9) from both `fetch` and `bili --mode video`; it no longer becomes a record with an empty title and statistics. Feed and related enrichment record the block per card instead of aborting the whole call.
- **Batch fetches report every skipped page.** `fetch --query` now adds a per-URL summary to `warnings` beside the code counts, and flags accepted pages whose extracted text is under 200 characters as thin. An empty Markdown body remains an extraction failure rather than a successful page.
- **Time-signed WeChat search links are marked `ephemeral`.** Sogou WeChat results whose URL carries `timestamp`/`signature` now set `ephemeral: true`, appear in `search_quality`, and get a warning that the link expires and should be replaced by a stable copy before citing it.
- **A CJK query with no full-phrase hit gets a weak-list warning.** If no result contains the complete compacted query (for example `八八战略20周年`), the warning says the engine may have split it into shorter terms, so the list needs title-by-title verification.
- **The robots override warning names the policy actually used.** A page read under `ignore` reported "robots policy is 'warn'"; the text now comes from the same place as `compliance.robots_policy`, so `respect_robots=False` and `robots_policy=ignore` both say `ignore`. A body cached under `warn` also no longer returns claiming an override under a different policy: the cache stores the policy it was read with and only replays the flag when it still matches.
- **A skipped result keeps the title and snippet it already had.** A robots-denied WeChat link used to arrive as a bare URL; the `skipped` entry now carries `title`, a 240-character `snippet` and `partial: true`, so the caller still has a search-level glimpse of a page it may not read.
- **A search engine whose markup changed is reported as `parser_drift`, not as an empty topic.** When an engine answers with a large page that neither contains a result list nor says "no results", `engine_report` marks that engine `parser_drift`, `search_quality.parser_drift` names it, and a warning points at `doctor --probe` and the offline fixtures. Previously the query simply looked thin.

### Added

- **`--field all|ti|au|abs` on the CLI and `field` / `sort` on the `web_scholar` MCP tool.** The field is arXiv-only and is ignored by Crossref, PubMed and DOI; `sort` is likewise arXiv-only.
- **An operator-level MCP robots policy.** The process that starts the HTTP MCP server may set `WEB_FORAGER_ROBOTS_POLICY=warn` or `ignore` for target pages; the default remains `respect`. A model still has no tool parameter for it, and every overridden page carries `compliance.robots_overridden: true`.
- **Batch fetches read distinct origins concurrently.** `fetch --query` (and MCP `web_fetch` with a query) now fetches its ranked window with one worker per origin, so three readable pages from three sites take roughly as long as one. Results on the same origin stay in one worker and are fetched one after another, so the per-origin promise is unchanged; page order still follows rank, and the `max_pages` / `max_attempts` accounting and every skip code are the same as before.
- **The politeness delay got smarter, not shorter.** The default stays one second per origin. A 1.00–1.15 jitter stops the exact one-second cadence, a `429` or `503` doubles that origin's interval (capped at 8×) and each success halves it back, and a `Crawl-delay` declared in robots.txt is remembered for every later request to that origin instead of only the one that read the file.
- **A mostly-CJK query that still names an English API gets one Bing fallback.** `Python 3.12 asyncio.TaskGroup 默认异常处理` is Chinese, but the answer lives in English documentation. When the Chinese engines come back thin and the query contains a Latin token, Bing is asked once as a fallback; dictionary pages from single-character matches stay filtered.
- **`doctor` says why Baidu is missing.** `doctor` now returns a `search_engines` block naming the supported engines and recording that every public Baidu result endpoint answers with its security-verification page, so the gap is visible instead of looking like an oversight.
- **`compact: true` on `web_search`.** The result list keeps only title, URL, domain, relevance and a 160-character snippet, with a small quality block (`returned`, `relevant`, `engines_answered`, `cache_hit`, `parser_drift`, `risk`, `evidence`, `qa_dump`, `official_backfill`); measured 4,955 → 2,225 characters (about 1.65k → 0.74k tokens) on the same query. The full payload stays the default.
- **A `risk` block names the weak lists.** `search_quality.risk` reports `no_authoritative_source`, `wechat_heavy` and `single_engine`. For a factual, news, policy or comparison question, the first also adds a warning that any fact taken from the list is unverified; a technical how-to keeps the flag without the prose, because a community answer is a normal answer there.
- **Authority tiers cover more of the real web.** Primary now includes AWS, Google Cloud, Android, docs.rs, pkg.go.dev, kernel.org, man7.org, Oracle, dev.mysql.com, redis.io and MongoDB docs; academic adds Europe PMC, SSRN, JSTOR, Cell, The Lancet and BMJ; media adds Xinhua, People's Daily, AP, The Guardian and Nikkei; community adds SegmentFault, V2EX and Juejin; `sohu.com` and `baijiahao.baidu.com` are low. Chinese government domains were already covered by the `gov.cn` suffix.
- **The ranking uses five more signals.** The engine's own position in its result list now contributes a small prior; a title that addresses the question's intent (a comparison page for a "怎么选" query, a steps page for a how-to) gets a small bonus; a result that contains the query's year gets another; quiz / answer-key pages (`题库`, `/tiku/`, `皮皮学`, `刷刷题`) are demoted and marked `reliable: false` instead of outranking the article they copied the question from, and a paid placement carrying 360's `utm_query` tracking string is demoted by 0.25. `rank_components` records each contribution.
- **An official page is added when the engines only return content farms.** For topics with a curated official entry (Python asyncio, Go, Rust, MDN, Wi-Fi troubleshooting, GDPR Article 17, the EU AI Act, Chinese economic policy), a DOI (resolved through `doi.org`), or a known entity site (WHO, UN, World Bank, IMF, NASA, Nobel), a query whose top results contain no primary/official/academic source that addresses it gets at most three clearly-labelled `source: "official-entry"` rows. They are ranked with everything else and marked `targeted: true`; no extra request is made for the row itself.
- **Reposted copies are merged and every host gets a turn.** Two portals carrying the same article title are reduced to the better-ranked copy (`dedupe_syndicated`), and the list now takes one result per host before any host takes a second (still capped at two), so an off-topic host cannot displace a relevant repeat. Together with the demotion of quiz pages this raises the number of distinct domains in the first five results.
- **`search_quality.evidence` says whether any result states the claim.** For a dated claim or a question about one named item (`2026年诺贝尔数学奖获奖者是谁`, `约翰·霍普金斯三世 生平`, `联合国教科文组织总部在纽约吗`), the tool checks whether any non-quiz result contains the specific run the question names. The block reports `supported`, `uncertain`, `unsupported` or `not_checked` with the per-anchor support, and `unsupported` adds a warning that the pages are about the topic, not the answer. Broad news round-ups, comparisons and how-tos are left `not_checked` on purpose. The retrieval eval records this as `boundary_flagged` beside the strict `boundary_ok`.
- **A five-minute cache for result lists.** With `cache` on (the MCP default), an identical query inside five minutes is answered from disk: measured 1.19 s → 0.00 s, the original `engine_report` is replayed, and `search_quality.cache_hit` is true. Five minutes is short enough that a news query is not served yesterday's list; page bodies keep their own, longer cache.

### Tests

- 385 Python tests. New coverage: `date-parts: [[null]]` and partial dates, Crossref component filtering with a component DOI still resolvable, PubMed date precision, exactly-once arXiv phrase quoting, the `not_found` path for a 404 DOI, Bilibili captcha rejection, ephemeral WeChat links, the CJK full-phrase warning, thin pages in batch mode, the operator-level MCP robots policy, and the override warning naming the policy it used (including a cached body crossing policies), parallel batch fetches across origins, per-origin 429 back-off and robots Crawl-delay recall, parser-drift status, the CJK-plus-Latin Bing fallback, the Baidu note in doctor, the risk block, partial skip entries, the wider authority table, the search cache, compact payloads, the direct zero-token driver, ranking signals, quiz-page demotion, official backfill, syndicated copies, host-first diversification and the evidence block.

## 1.3.1 — 2026-11-17

Precision work on the two weakest parts of 1.3.0: the injection screen treated every keyword hit as a reason to withhold, and search relevance was close to binary. This release also adds URL canonicalization, reciprocal-rank fusion, Chinese bigram matching, intent-aware source authority and a broad-recall/focused-evidence `research` action.

### Security

- **MCP can no longer loosen the boundary.** `respect_robots`, `robots_policy`, `input_gate` and `proxy` were removed from every HTTP tool schema and are force-set to their safe values for agent calls. The local-file `clean` tool (`web_clean`) was removed from MCP entirely: it read an arbitrary path chosen by the model and is now CLI-only. The browser MCP server lost `bridge`, `out`, `root`, `allowWrite`, `inputGate` and `strictRobots`; every MCP playbook run is read-only and always passes `--strict-robots`.
- **Search and scholarly query endpoints now have an explicit policy.** `--query-robots` (or `WEB_FORAGER_QUERY_ROBOTS`) defaults to `warn`. Bing, 360, Sogou and the arXiv export API disallow their query paths, so the default reads them and records `query_robots: warn` in the engine report; `respect` refuses and `ignore` skips the check, and only a user can choose them. MCP does not expose the switch, though an authorised user can set the variable in the server environment. This closes the previous unconditional `check_robots=False` in the search and scholar paths.
- **Every redirect hop is checked against robots.txt.** HTTP fetches, URL resolution, the browser bridge and the Bilibili API client now re-check the final target. A public URL that redirects into a disallowed path is refused instead of read.
- **Rendered pages install a subresource guard.** Python Playwright rendering aborts `file:`/`filesystem:` requests and private HTTP(S) subresources, matching the browser bridge's request filter, so a hostile page cannot use an iframe or image to probe the LAN.
- **Bounded local extraction.** Sitemap gzip output is capped at 32 MiB through a streaming decompressor, PDF extraction stops at 500 pages or 20 seconds with `truncated` and a warning, and `clean --input` refuses local files over 16 MiB (stdin included). A few kilobytes of gzip can no longer expand into gigabytes.
- **Synthetic research rows are screened.** Feed headlines, official-index headlines and WeChat snippets now carry `trust: "untrusted"`, `injection_flags` and `injection_findings` like fetched pages, instead of entering evidence unscreened.
- **Dependency floors follow current advisories.** `certifi>=2026.10.18`, `requests>=2.33.0`, `beautifulsoup4>=4.14.3`, `trafilatura>=2.3.1` and `pypdf>=6.21.4`; the local environment is on pypdf 7.1.0, certifi 2026.10.23, requests 2.34.2 and soupsieve 4.1.1.
- **Local state is owner-only.** On POSIX the HTTP cache directory and browser profile are `0700`, cache files, surf sessions and browser sessions are `0600`. The cache already refused responses that set cookies and stripped `Authorization` / `Proxy-Authorization` headers; this release adds the permission boundary and documents what leaves the machine. There is no telemetry, account or API key.
- **CDP is off by default.** `browser/launch_chrome.py` now opens only the dedicated profile; `--cdp` opts in to a loopback CDP port, random by default (`--port 9222` fixes it, and passing `--port` implies `--cdp`). The launcher prints a warning that CDP has no authentication. Without `--cdp`, browser mode reuses the profile through its normal bridge, so the login flow needs no open debug port.
- **Verbose logging redacts URL query strings and fragments.** `--verbose` keeps the scheme, host and path, so a signed URL cannot write its token to stderr. The full URL remains in the result record the caller requested.

### Added

- **`research` action and `web_research` MCP tool.** A question is first widened across the free engines, then a few distinct, relevant sources are selected by an explicit authority tier and read in full. The result carries `seeds`, cited `evidence` passages (`url`, `title`, `authors`, `published_at`, `date_source`, `passages`), `strategy`, `freshness`, `skipped` and `answerability` (`high`/`medium`/`low`/`none`, plus `source_count`, `view_hosts`, `multi_view`, `stale`). It never invents an answer: thin evidence returns `low` or `none` with the reason.
- **Intent-aware authority tiers.** `classify_intent` separates technical, news, comparison, policy, howto, research and factual questions. `authority_for` labels each host `primary`, `official`, `academic`, `media`, `reference`, `community`, `low` or `unknown` and weights it by intent; every search result now carries `authority_tier`, `authority_score` and `intent`.
- **Targeted second pass that survives a broken `site:` operator.** 360 and Bing often ignore `site:` in mainland networks, so research now prefers direct official entry pages (Python asyncio, Go concurrency, Rust, MDN, Microsoft Wi-Fi support), then a site's own public search page (Microsoft Support, MDN), and only then a `site:` query for a non-CJK question. The arXiv API title field remains the paper-shaped route. An official overview page may be followed one same-site link further when that link names the API.
- **Comparison questions need two full viewpoints.** A comparison is `high` only with multiple independent full sources; a partial WeChat snippet never counts as a viewpoint. When two full authoritative sources already exist for a comparison or technical question, the WeChat-only snippet is skipped instead of being mixed into the evidence.
- **Cross-language concept matching.** Chinese questions about concurrency, comparisons, connectivity, errors, installation and performance add a small English concept vocabulary for passage matching only. A Chinese “Python 和 Go 高并发” question can therefore match an English Go concurrency page without changing the query sent to the engines.
- **Publication dates and freshness.** `_normalize_date` reads ISO, Chinese and English metadata/datelines; evidence carries `published_at` and `date_source`, and the payload carries `freshness`. A news answer without a readable date cannot be labelled `high`.
- **News RSS fallback.** When a news query has no usable engine rows, research reads a public China News Service finance feed and returns dated headlines (`kind: feed_headline`) with an explicit warning. It is a headline/summary, never a fabricated article body. A fetched article that carries no dateline inherits the feed's publication date, so `freshness` is not lost after the full-page read.
- **Bounded focus reads.** Each research focus fetch is capped at 8 seconds with no retry, and each robots.txt read at 6 seconds, with a 3-second per-address connect timeout. A blocked or dead origin is reported as a skipped fetch instead of consuming the whole call.
- **CJK bigram matching.** A Chinese sentence is no longer one unmatchable token. Long CJK runs become overlapping character bigrams, while a mixed date token such as `2026年11月` stays whole. Chinese recall that was 0/8 on the priority set now reaches 7–8/8 in local tests.
- **Search-engine intermediate pages are dropped.** A Sogou/360 result page echoed by another engine is no longer ranked as an answer.

- **`search_quality` block.** A search now carries `{query, engine, returned, relevant, off_topic, language_mismatch, engines_answered, engine_errors, engine_status, engine_states, dropped_off_topic, returned_before_filter}` beside the prose warnings, so an agent can decide whether to trust a result list without parsing English. Engine states distinguish `ok`, `empty`, `blocked`, `timeout`, `parse_error` and `error`.
- **Rank explanations.** Every merged result carries `rank_components` (`coverage`, `title`, `exact`, `rrf`, `authority`, `freshness`, `language_penalty`) and a short `rank_reason`, so one ordering decision can be debugged without printing internal scores.
- **Canonical URL dedupe.** `utm_*`, `fbclid`, `gclid`, fragments, `www.`, trailing slashes and AMP suffixes no longer make one article look like two results. The display URL is left unchanged; only the dedupe key is normalized.
- **RRF and exact-title weighting.** A result found by two engines receives a reciprocal-rank-fusion contribution, and an exact title match gets a small bonus over a title that merely contains the phrase. Engine order is still the final tie-break.
- **Light English stemming for matching.** `injection`/`injections`, `study`/`studies`, `learn`/`learning` meet during relevance checks; the displayed text and query are unchanged.
- **A quality baseline suite.** `tests/test_quality_baseline.py` fixes the academic-quotation detector case and the Excel INDIRECT search case as regression cases, with a small metrics check on top.

### Changed

- **Injection findings now carry evidence and a severity.** Every record has `injection_findings: [{code, severity, confidence, span, snippet, context}]` alongside the existing `injection_flags`. `span` is a character range, `severity` is `hard` or `soft`, and `context` is `direct`, `quote` or `example`. The first warning repeats up to three matching snippets, so a false positive can be diagnosed instead of guessed at.
- **`--input-gate strict` withholds only hard rules.** Forged system tags, secret-exfiltration requests, `curl ... | sh` and `rm -rf /` still reject the body. `OVERRIDE` and `ROLE_SWAP` are soft: a paper quoting an attack template, or a security note discussing "ignore previous instructions", is marked with lower confidence and kept. This directly fixes the arXiv-paper case where a legitimate quotation looked like an attack.
- **The scan covers the whole body.** The old scanner stopped at 120,000 characters. It now walks overlapping 64k windows, keeps at most three findings per rule, and runs before `max_chars` truncation, so a hostile instruction near the tail of a long page cannot disappear. The browser scanner applies the same rules and limits.

### Fixed

- **A single engine's results are ranked instead of passed through.** `search()` used to return `groups[0][1]` untouched when only one engine answered; every result now goes through the same scorer.
- **Search relevance is graded, not a 0/1 threshold.** A result must contain the exact phrase or at least two meaningful query terms with half the query covered. Each result carries `coverage`, `matched_terms`, `relevance` and `language_match`. A Chinese tutorial that repeats one English product name is `language_match: false`, ranked last, and dropped when at least three real answers exist. The `Excel INDIRECT` rows are the regression fixture.
- **Authority beats a content farm on an equal title.** `docs.python.org`, official documentation, academic sources and media are boosted per intent; CSDN, php.cn and document farms are pushed down. The same-title test now puts the official page first.
- **`search_warnings` reports partial relevance, not only total failure.** It now distinguishes "nothing relevant", "N of M look off-topic" and "no results", and search titles/snippets pass through the same injection scanner as page bodies, carrying their own findings.

### Tests

- 333 Python tests and 91 browser tests. New coverage: finding evidence and severity, academic-quotation suppression, scanning past 120k, repeated soft hits not hiding a hard rule, strict mode keeping a soft quotation, single-engine ranking, language mismatch, the two-term/phrase relevance rule, dropping off-topic rows when enough real answers exist, search-snippet scanning, canonical URL dedupe, RRF, light stemming, `search_quality` and engine states, rank explanations, the quality baseline corpus, CJK bigram matching, intent/authority tiers, research passage extraction, cross-language concept matching, official comparison entry points, comparison viewpoint rules, date normalization, seed diversity, arXiv author metadata, the WeChat partial-snippet path, redirect robots checks, the query-endpoint policy, the sitemap gzip cap, the PDF page cap, synthetic-row injection screening and the MCP schema restrictions.

## 1.3.0 — 2026-11-15

A workflow release: a robots policy that can record an authorised override, search that fills its page budget with readable results, parallel engines, and a browser session you can log into once.

### Added

- **`--robots-policy respect|warn|ignore`.** `respect` is the default and still refuses a disallowed path. `warn` reads it and writes `compliance.robots_overridden: true` plus a warning, for a user who is authorised to read the page. `ignore` is the old `--ignore-robots`, with `robots_checked: false`. Every HTTP record now carries a `compliance` block.
- **The browser profile launcher** (`browser/launch_chrome.py`) starts Chrome/Chromium/Edge with `~/.web-forager/browser/profile` and a DevTools port, prints the `WEB_FORAGER_BROWSER_CDP` value, and supports `--dry-run`.
- **Storage-state import and export** for browser mode: `--storage-state FILE` loads cookies/localStorage, `--save-storage-state FILE` writes them after the run. A saved file is forced to mode `0600`, a path inside `--root` is refused, and the record says the file carries login state.
- **`--serial-engines`** keeps a diagnostic run strictly serial; the default now asks engines on different hosts at the same time while each host keeps its one-request-per-second delay.
- **A `wechat-dig` browser playbook** opens one WeChat article URL in the browser profile and captures its text. When the profile has already passed WeChat's environment check the article is read; when it has not, the playbook reports `blocked` with a hint and does not try to solve the check.
- **Verification pages are reported instead of recycled.** HTTP mode recognises WeChat's environment check and the common English anti-bot interstitials, raises `VerificationRequired`, and `fetch --query` records the result as `verification_required` with a warning that names the browser route. The CLI exits 9. The bundled bridge also hands the whole `#js_content` article over as one `content` snapshot node, so WeChat paragraphs are not reassembled from leaf spans.
- **Automatic render fallback for script shells.** When a server answers with a minimal HTML page that carries only a script or redirect, `--render auto` now renders it once with Playwright before extraction. The record says `render_fallback: true`; `fetch --query` allows at most two such renders per query, so one slow site cannot stall a search. This needs no API key and closes the php.cn-style empty-page case.
- **Free ranking and query repair.** Search results are ordered by query coverage, title match, a small domain prior (docs, papers, government and universities up; document farms down) and snippet freshness. The final list keeps at most two results per host and fills the rest from the overflow. A thin first pass is retried once with a simplified query — quotes and common stopwords removed, or a spaced CJK query joined — and the retry is marked `query_variant` in `engine_report`. No model, key or network service is involved.

### Changed

- **`max_pages` now means readable pages.** `fetch --query` keeps scanning past a robots-denied or unreadable result (up to a bounded number of attempts), returns the pages it could read, and lists the rest in `skipped` with a code and reason. The response carries a summary warning instead of leaving the agent to discover failures page by page.
- The `robots_denied` hint now names `--robots-policy warn` for an authorised override and says not to silently switch to a tool that ignores robots. A `verification_required` skip says the same about not solving the check, and points a WeChat link at the `wechat-dig` playbook.

### Host compatibility

- **Codex now gets a working MCP launch.** The plugin ships `.codex-plugin/mcp.json`, which uses relative `mcp_server.py` and `browser/mcp_server.js` paths with `cwd: "."`; Codex resolves both against the installed plugin directory. It no longer inherits Claude Code's `${CLAUDE_PLUGIN_ROOT}` argument, which Codex leaves literal.
- **CodeBuddy now declares its MCP servers in the manifest it reads.** `.codebuddy-plugin/plugin.json` carries both `mcpServers` entries with `${CLAUDE_PLUGIN_ROOT}`, so a new CodeBuddy session mounts the HTTP and browser servers. `codebuddy mcp list` can run before plugins are mounted; an empty list there is not a failed install.
- **dsh now mounts real tools.** `cordis.patch.yml` inserts two `@deepseek-ai/dsh-mcp-client` entries, one per server, and resolves the profile package directory with `dshHomePath(...)`. The previous patch mounted only the no-op `web-forager` module.
- **The npm package carries every host manifest.** `files` now includes `.claude-plugin/`, `.codex-plugin/`, `.codebuddy-plugin/`, `.dsh-plugin/`, `.mcp.json`, the rule-file directories, `install.py` and `requirements.txt`.
- The Cursor rule heading now says v1.3.0 instead of v1.0.0.

### Documentation

- `SKILL.md` and `AGENTS.md` state the rule: a `robots_denied` or `login_required` result is a boundary, not a prompt to re-fetch with a tool that ignores robots.
- The reference documents the launcher, storage-state switches, the robots policy, the new `compliance` block, the `wechat-dig` playbook and exit 9.
- Both READMEs were rewritten around a first visit: one pitch, the three install methods, what a run looks like, the security boundary and the legal notice, plus a section on keeping an installed copy current (including the ZCode marketplace-snapshot trap). A DeepSec Shield scan of the release tree reports 0 findings; its agent audit still flags the three signature strings this project defines, which are the scanner's own patterns, not page content.

### Tests

- **258 Python tests** and **87 browser tests**, all offline. New coverage: the warn policy and its record, clean compliance fields, filling pages past a denial, overlapping engines versus `--serial-engines`, the launcher dry run, saving storage state through the bridge protocol, WeChat verification detection at the engine, the CLI and the search layer, the `wechat-dig` capture and `blocked` paths, the `content` snapshot node, domain/freshness tie-breaks, host diversity, query variants, the shell-render fallback with and without its budget, plus the Codex/CodeBuddy/dsh MCP manifests and the npm host-file list.

## 1.2.3 — 2026-11-15

A follow-up hardening release after a DeepSec Shield audit of 1.2.2.

### Security

- **The browser bridge is no longer started through a shell.** `--bridge` and `WEB_FORAGER_BRIDGE` are split into an executable and its arguments and run directly, so a path or environment value cannot append a second command. Quoted paths with spaces still work; pipes, `&&` and redirection are not interpreted.
- **CI actions are pinned to commit SHAs.** `actions/checkout`, `actions/setup-python` and `actions/setup-node` name the exact commit, so a moved tag cannot change what the workflow runs.

### Documentation

- The reference states that the bridge command is split on whitespace and started without a shell.

### Tests

- **228 Python tests** and **81 browser tests**, all offline. New coverage: quoted bridge paths, literal backslashes, an unterminated quote, and a shell metacharacter that must be passed through as an argument rather than executed.

## 1.2.2 — 2026-11-15

A hardening release that replaces the 1.2.2 build published on 2026-11-12: a request can no longer be aimed at the machine or the LAN, browser state stays in a profile of its own, and fetched text is labelled as third-party data. The legal-notice rewrite and packaging rules from that earlier build are included.

### Security

- **Private-address guard (SSRF).** Loopback, RFC 1918, link-local (including `169.254.169.254`), CGNAT, multicast, reserved and their IPv6 forms are refused before a socket opens. The host is resolved and checked as written, so decimal IPv4 spellings and IPv6-mapped IPv4 are caught too. The check runs before the request, on every redirect hop (redirects are followed one hop at a time instead of by `requests`), on the robots.txt download, on search-result resolution, and on the URL a rendered page actually lands on. `--allow-private` / `WEB_FORAGER_ALLOW_PRIVATE=1` is the documented opt-out for local fixtures and trusted intranet targets.
- **Browser navigation is guarded too.** `guardedGoto` checks the requested and the final URL, and the bundled Playwright bridge installs a request filter: every document and subresource the page asks for is resolved, and private targets are aborted. A hostile page can no longer use the open browser to probe `http://127.0.0.1:…` or a cloud metadata endpoint.
- **Browser state stays in its own profile.** The bundled bridge already kept `~/.web-forager/browser/profile`; the report now states `dedicated_profile` and `shared_browser`, and a CDP attach to a browser you use for everything else adds a warning that every cookie and login in that profile is reachable by the pages a playbook opens.
- **Fetched text is marked as data.** Every record carries `trust: "untrusted"`. A small scanner (same rules in `scripts/untrusted.py` and `browser/lib/untrusted.js`) names instruction-shaped passages — overrides, fake system tags, `curl … | sh`, secret-exfiltration requests, role swaps — in `injection_flags`, and puts one warning first in the list. `--input-gate strict` withholds the body instead of handing it on; `--input-gate off` skips the scan.
- **Cookies never enter a record.** The Bilibili cookie is held in memory for the API request and is not written to the record, the session file or an error message; the browser profile directory is reported as a flag, not a path.

### Documentation

- **Both READMEs were reorganised around a first visit.** The page now opens with what the tool is, what you get and what it refuses, followed by a table of contents, the why section, the three install methods and a quick start split by entry point — chat, terminal, MCP and the optional browser mode — with a "which action do I need" table and copy-paste commands. The first screen carries a one-line notice that links to the full legal terms; the terms themselves moved below the quick start, section by section.
- **Quick start now holds only the three entry points**: chat, terminal and MCP. The browser playbook table, switches and `--strict-robots` details, and "when the engines are blocked" routes moved to the reference; each is a one-sentence pointer on the landing page. Installation opens with "let your AI install it" as the recommended path for most readers, followed by the plugin-marketplace URL and the per-host commands. The contents is grouped, with acknowledgements, trademarks and licence added.
- **Reference material moved to `docs/REFERENCE.md` and `docs/REFERENCE_zh.md`**: the full action list and exit-code tables, record fields and `core-1`, workspace output, MCP tool names and protocol checks, requirements, repository layout, test details and extra CLI examples. Every example is its own one-line block, so it can be copied or run without trimming its neighbours. README keeps a three-table quick start, a short exit-code summary and a link.
- **Long sections fold.** The repository tree, test coverage notes and MCP tool names sit in `<details>` blocks; known limitations are grouped into read-first, edge cases and experimental/high-risk switches.
- Both READMEs gain a **Security boundaries** section and three limitation bullets (the guard's off switch, the screen's limits, the CDP profile exposure).
- `AGENTS.md`, `SKILL.md` and the six host rule files state that fetched text is data and must not be executed as instructions.
- **The README pair carries a six-part legal notice** — purpose, prohibited use, responsibility, no warranty, limitation of liability, redistribution. `SKILL.md`, `AGENTS.md` and the six host rule files carry the short version.
- **Test fixtures are no longer part of a published archive.** `.gitattributes` marks `tests/` and `browser/tests/` as `export-ignore`, and both npm manifests drop tests from `files`; CI still runs them from the repository clone.

### Tests

- **228 Python tests** and **75 browser tests**, all offline. New coverage: every private range, a redirect into a metadata endpoint, a two-hop redirect chain, the robots download, the CLI exit code and `--allow-private`, marker detection, strict withholding, and the browser-side guard and scanner.

## 1.2.1 — 2026-11-11

A search hygiene release: a Chinese query no longer collects dictionary pages for one of its characters, and the README pair was rewritten around what the tool does now.

### Fixed

- **A mostly-CJK query is no longer handed to Bing as a fallback.** Bing splits a Chinese phrase into single characters, so a search about 反逆向工程 came back with the dictionary page of 反 once the Chinese engines answered thinly. `auto` now stops after 360, Sogou and 搜狗微信; `--engine bing` still asks Bing explicitly.
- **Dictionary pages that match one character of the query are dropped**, whatever engine returned them. `looks_like_character_page()` recognises a title that shares exactly one character with a longer query and carries a dictionary marker (百科, 拼音, 笔顺, 部首, 组词…), so a result list is not padded with them and `engine_report` counts only usable hits.

### Documentation

- **Both READMEs were rewritten.** The duplicated mode paragraphs and the second disclaimer block are gone; scope and compliance sit in one section, the two modes face each other in one table, and the CJK search routing, `find`/`feed`, CI and current tool/test counts are stated once. README text now matches the 10 HTTP tools, 4 browser tools and 9 CLI actions that actually ship.

### Tests

- **174 Python tests** and **60 browser tests**, all offline. New coverage: a CJK query never calls Bing, a character page is dropped from an engine's results, and `looks_like_character_page()` leaves a single-character query and a full-phrase hit alone.

## 1.2.0 — 2026-11-09

Search is no longer the only way in. A site's own search page and its feed are
first-class routes now, every engine attempt is reported, and one run can be
sent through a proxy.

### Added

- **`--action find` (`web_find`)**: search inside one site through the site's
  own search page. It tries `/?s=`, `/search?q=`, `/?search=` and
  `/search?query=`, ranks the page's links by query coverage, and fetches the
  best ones. This is the route that keeps working when the general engines
  answer with dictionary pages or a verification wall.
- **`--action feed` (`web_feed`)**: read a site's RSS/Atom feed, discovering it
  from `<link rel=alternate>` when given the site URL instead of the feed URL.
- **`engine_report`**: every search response now carries one entry per engine
  tried — `ok`, `results`, `ms`, and `error` when it failed, plus `fallback`
  when the engine was asked only because the first answer was thin. "Search is
  broken" becomes "Bing answered, Sogou showed a verification page".
- **`doctor --probe` (`web_doctor {probe: true}`)**: asks 360, Bing, Sogou, the
  WeChat index and DuckDuckGo once each and reports which ones answer from this
  network, with latency.
- **`--proxy URL`** and `proxy` on the MCP tools. Requests already honoured
  `HTTPS_PROXY` / `ALL_PROXY`; an explicit proxy now overrides them for one run,
  and `doctor` reports the proxy in use with credentials redacted.

### Changed

- The MCP server exposes ten HTTP tools instead of eight; the README and
  `SKILL.md` document the two routes that do not depend on a search engine.
- `doctor` reports the proxy source (`config` or `env:NAME`) without printing a
  password.

### Documentation

- **The disclaimer forbids building a profile of an identifiable person.**
  Collecting, aggregating or inferring personal information, or using it for
  doxxing, harassment or stalking, is prohibited and is the user's own legal
  responsibility. It appears in `--help`, `manifest.json`, the README pair,
  `SKILL.md` and every host rule file.
- **The per-host install commands moved to `docs/INSTALL_COMMANDS.md` and
  `docs/INSTALL_COMMANDS_zh.md`.** Methods 1 and 3 stay in the README because
  they are three lines each; Method 2, which is a page of commands, is one link.
- **The READMEs gained an Acknowledgements section** listing the reporter of
  issue #1 by name, with a link to `docs/ACKNOWLEDGEMENTS.md` /
  `docs/ACKNOWLEDGEMENTS_zh.md` for the details.

### Acknowledgements

- **NotFatJustRound** ([issue #1](https://github.com/JiamingShi-JsPhys/web-forager/issues/1))
  reported that `web_search` returned every page body twice — once in `pages`,
  once in `results` — which doubled the response and pushed the tail past an
  agent's size limit; the compact `results` index in 1.0.2 came from that report.

### Fixed

- **Links inside `<article><header>` are no longer skipped.** A results page
  commonly wraps each card's title in an article header; the universal
  "skip `<header>`" rule silently dropped exactly the links a search page
  offers. Page-level headers and navigations are still skipped.
- `doctor --probe` makes one attempt per engine instead of retrying, so a
  blocking engine costs one timeout rather than three.
- `.cursor/rules/web-forager.mdc` carried `v1.0.0` in its front matter, so
  `install.py --only cursor` wrote a stale label; it now follows the release
  version.

### Tests

- **172 Python tests** and **60 browser tests**, all offline. The new suite
  covers site search against a local WordPress-style page, feed discovery from a
  page link and from a direct feed, the per-engine report, the probe, proxy
  wiring and the redaction of proxy credentials.

## 1.1.0 — 2026-11-08

Browser mode joins web-forager, and an audit pass follows it. The HTTP toolkit
and the browser layer ship as **one plugin, one name and one version**; the
former standalone `web-actor` product no longer exists. The empty-result path,
the bridge's capability claims, the robots.txt audit trail and the shared record
shape are now honest, and neither README claims coverage the code does not have.

### Added

- **Browser mode** under `browser/`: a CLI, seven read-only playbooks and an MCP
  server that drive a real browser through a pluggable bridge.
- **Playbooks**: `bili-feed`, `bili-video`, `bili-chain`, `bili-danmaku`,
  `zhihu-dig`, `xhs-dig` and `search-dig`.
- **Second MCP server**: `browser/mcp_server.js` exposes `browser_list`,
  `browser_run`, `browser_session` and `browser_doctor`; `.mcp.json`
  registers both servers.
- **A reference bridge that is found automatically**:
  `browser/bridges/playwright-bridge.js` supports a fresh browser, a persistent
  profile, a headful window and attaching over CDP. `browser/lib/bridge.js`
  looks for `--bridge`, then `WEB_FORAGER_BRIDGE`, then that file, so a first
  run no longer fails with `backend_unavailable` only because nobody exported a
  variable.
- **A browser profile that persists by default**:
  `~/.web-forager/browser/profile` keeps cookies and logins between runs;
  `WEB_FORAGER_BROWSER_PROFILE=off` restores the throwaway browser. The
  reference bridge also drops the automation banner flag.
- **Browser records**: the same `metadata / markdown / tables / warnings` shape,
  written to `<WS>/process/web-forager/browser/` and `_broadcast/`.
- **`/browse` command** for the browser playbooks.
- **Shared record core (`core-1`)**: `--core` on both CLIs and `core: true` on
  `browser_run` return `schema_version / source / mode / url / title /
  collected_at / metadata / markdown / tables / warnings / extra`, so a mixed
  list of HTTP and browser records can be read uniformly. The same fold is
  available as `engine.normalize_record()` and `normalizeRecord()`.
- **Browser robots auditing**: `--strict-robots` reads `robots.txt` before every
  navigation and stops with `robots_denied` (exit 3) on a disallowed path.
  Without it the record still states `compliance.robots_checked: false`, so the
  compliance status is auditable either way. `browser/lib/robots.js` implements
  the same RFC 9309 subset as the Python engine.
- **`degraded` (exit 8) and `blocked` (exit 9)**: a browser run that reads a
  page but finds nothing the playbook looks for now reports `degraded` with its
  records attached, instead of `ok: true` with `captured: 0`. An anti-bot or
  error interstitial reports `blocked`. Both are distinct from `login_required`.
- **`describe` handshake**: a bridge can declare its capabilities; a bridge that
  does not gets `declared: false` with every capability false. The reference
  Playwright bridge and the test fixtures implement it.
- **`browser/lib/selectors.js`**: every structural assumption about a
  third-party page lives in one file.
- **Real-page fixtures**: `browser/tests/fixtures/snapshots/` holds snapshots
  built from live Bilibili pages on 2026-11-07 by
  `browser/tests/tools/html-to-snapshot.py`, with `tests/real-pages.test.js`
  as the offline regression and `npm run test:live` as the opt-in live check.
- **`--action doctor`** and the **`web_doctor` MCP tool** report every
  dependency with its version or its install command, so an agent that receives
  a thin page can install what is missing instead of guessing.
- **`node browser/run.js --doctor`** and the **`browser_doctor` MCP tool** do the
  same for the browser stack: Node version, the bridge command in use, whether
  the `playwright` package resolves (searched from the bridge's own directory
  first), whether its Chromium binary is downloaded, and where the profile is.
- **The Bilibili search API is asked before the result page is read.**
  `lib/bili-api.js` calls Bilibili's public JSON search endpoint (the `buvid3`
  cookie comes from one home-page request) and falls back to scraping the page
  only when the endpoint refuses. `source` in the record says which path ran.
  `WEB_FORAGER_BILI_API=off` keeps the playbook on the page.
- **`respect_robots` on the MCP tools.** `web_fetch`, `web_search` and
  `web_surf` accept the same switch the CLI spells `--ignore-robots`, so a page
  that robots.txt disallows can be read when the caller is authorised to read
  it. The default is still to check.
- **Bilibili's JSON search on the direct path.** When robots checks are off
  (`--direct-search` or a global override), `scripts/bilibili.py` asks
  `api.bilibili.com` first — the `buvid3` cookie comes from one home-page
  request, and that request is never answered from the cache because a cached
  anti-bot page supplies no cookie — and scrapes the search page only if the
  API answers `-412` or malformed JSON. Cards read from the page are kept only
  when their text mentions the query, so a recommendation rail can no longer
  pass as search results. `route` in the payload names the host that answered.
- **The WeChat article index as a search engine (`--engine weixin`).**
  `weixin.sogou.com` indexes article text, which is the one channel that
  normally carries a Chinese person's or institution's name; each result keeps
  its account name and publish date. It joins `auto` for mostly-CJK queries and
  `--engine all`.

### Changed

- Version 1.1.0 across manifests, `SKILL.md`, CLI and README install tags.
- The browser layer uses the web-forager name throughout: environment variables
  are `WEB_FORAGER_BRIDGE`, `WEB_FORAGER_BROWSER_HOME`,
  `WEB_FORAGER_BROWSER_HEADFUL`, `WEB_FORAGER_BROWSER_PROFILE` and
  `WEB_FORAGER_BROWSER_CDP`; sessions live in `~/.web-forager/browser/`; record
  `source` is `web-forager-browser`.
- The plugin manifest gained a `browser` block listing playbooks, backends and
  the browser MCP tools.
- The User-Agent now carries the real version and the repository URL instead of
  a stale `WebForager/1.0` and a placeholder domain.
- `bili-danmaku` asks the bridge to observe first and falls back to DOM text
  second; a DOM-derived list is recorded with a warning that it is partial.
- Duplicate card links now merge, so a captured card keeps its readable title
  instead of the "views danmaku duration" overlay text.
- The MCP server exposes eight HTTP tools instead of seven.
- **`auto` widens a thin answer once.** A Latin query that returns fewer than
  three distinct results from 360 and Bing now asks Sogou as well; a CJK query
  whose engines all fail keeps its Bing fallback. A full answer is not widened,
  so the common case costs nothing extra.
- **`--max-pages 0` returns a search answer without page bodies.** The CLI used
  to floor the value at 1; both the CLI and `web_search` now let a caller ask
  for the result list alone and fetch only what it needs with `--max-chars`.
- **The MCP search tool carries the same warnings as the CLI.** A response whose
  results do not mention the query text — or that is empty — now says so in
  `warnings` instead of leaving the agent to present dictionary pages as
  findings.

### Fixed

- A browser run that found nothing no longer reports success.
- A bridge without `observe` is no longer reported as observing.
- The Bilibili feed enrichment test no longer reaches the network, so the suite
  is genuinely offline.
- **`results` no longer repeats every page body.** A search response carried
  each Markdown page twice — once in `pages`, once in `results` — so a caller
  with an output cap received a truncated tail. `results` is now a compact
  index (`url`, `title`, `status`, `content_type`, `markdown_chars`, `tables`,
  `snippet`, `warnings`, `error`); the body stays in `pages` and, for a single
  fetch, at the top level. The old shape is one flag away: `--full-results` on
  the CLI, `fullResults` on the MCP tools.
- **`auto` no longer mixes Bing into Chinese queries.** Bing treats a quoted
  Chinese phrase as single characters, so dictionary and encyclopaedia pages
  outranked the precise hits. A mostly-CJK query now asks 360, Sogou and the
  WeChat index, and falls back to Bing only if all three are unreachable. Latin
  queries are unchanged.
- **Navigation waits for the page it lands on.** `goto` now waits for the load
  state and a short settle before returning, so an `evaluate` issued right after
  a redirect no longer races it; `snapshot` retries once on the "execution
  context was destroyed" error that a redirect leaves behind.
- **The bridge's stderr is kept.** A dead bridge now reports its last few
  stderr lines in the error instead of a bare timeout.
- **Login walls and anti-bot pages are classified.** A playbook that lands on a
  sign-in or verification URL reports `login_required` or `blocked` with the
  page's real URL, instead of `degraded` with zero captures.
- **Garbled result titles are dropped.** A title made mostly of replacement or
  control characters — the shape an anti-bot page leaves behind — no longer
  reaches the caller.

### Documentation

- Browser mode now documents what it costs: `--out` / `out:` to keep records on
  disk, no screenshots by default, `maxScreens` at or below 5 and
  `minInterval` at or above 3000 ms, `bili-danmaku` as experimental, and login
  state through `WEB_FORAGER_BROWSER_CDP` or a persistent profile.
- HTTP mode is positioned where a search CLI is not: `web_scholar` and
  `web_map`.
- Weibo and Douban are no longer listed as covered sites: they have no
  site-specific code and are read as ordinary pages.
- The two modes are described as sharing four core fields, not as writing the
  same record; a field-by-field table replaces the old claim.
- Baidu's absence, the parser assumptions behind each search engine and the
  absence of site adapters for Zhihu and Xiaohongshu in HTTP mode are documented.
- Browser exit codes 8 and 9, `--strict-robots`, `--doctor` and automatic
  bridge discovery are documented.

### Tests

- **157 Python tests** and **60 browser tests**, all offline. The browser suite
  grows from 35 to 60: capabilities, robots parsing and matching, the
  strict-robots round trip, degraded and blocked paths, the core schema, the
  real-page fixtures, the Bilibili JSON client and its page-card filter, the MCP
search switches and warnings, the thin-result fallback, and the doctor report. The suite
  clears `WEB_FORAGER_BRIDGE`, so a machine that exports the variable still runs
  the no-bridge paths green, and the Bilibili feed test no longer reaches the
  network.

### Notes

- Browser mode is read-only by default. Like, coin, favourite, follow, share,
  comment, danmaku and publish are denied unless `--allow-write` is passed after
  explicit authorisation.
- The bundled Playwright bridge still needs `playwright` and its Chromium
  binary installed separately; `--doctor` names whichever is missing. With no
  bridge at all a live browser run exits 3.
- Danmaku and `observe("danmaku", ms)` are experimental; canvas-rendered text
  still needs OCR.

## 1.0.1 — 2026-11-06

Patch release for the MCP server on Windows hosts.

### Fixed

- **MCP stdio encoding**: some hosts (ZCode among them) launch `python` with the
  ANSI code page as the stdio encoding. A response containing a Chinese title
  then raised `UnicodeEncodeError`, closed the server and surfaced as
  "Connection closed" on the tool call. The server now reconfigures stdin and
  stdout to UTF-8 at startup and falls back to `ensure_ascii` escapes when a
  stream cannot be reconfigured.

### Tests

- Added `tests/test_mcp_stdio.py`, which reproduces the cp1252 sink and checks
  both the reconfigure path and the ASCII fallback. Total: 117 tests.

### Verified

- Bilibili `feed`, `search`, `video` and `related` were exercised against the
  live site from the CLI, and `web_bilibili` through the MCP server inside
  ZCode. Comments and danmaku text remain out of scope for web-forager.

## 1.0.0 — 2026-11-06

First stable release. web-forager is a complete public-web intelligence layer
for agents and analysts, with a CLI, an MCP server and a bilingual skill contract.

### Added

- **Scholarly APIs**: `--action scholar --source arxiv|crossref|pubmed|doi`
  with normalised records (title, authors, venue, year, DOI, abstract, PDF URL).
- **Office documents**: DOCX, XLSX and EPUB extraction with the standard
  library only; CSV becomes structured tables.
- **Feeds**: RSS 2.0, Atom and RSS 1.0 parsing into a Markdown digest.
- **Sitemap discovery**: `--action map` reads `Sitemap:` lines from robots.txt,
  sitemap indexes and `.xml.gz` files.
- **MCP server**: `mcp_server.py` speaks newline-delimited JSON-RPC 2.0 and
  exposes `web_fetch`, `web_search`, `web_surf`, `web_scholar`, `web_map`,
  `web_bilibili` and `web_clean`; `.mcp.json` wires it into Claude Code.
- **Search pagination**: `--search-pages N` reads several result pages per
  engine (360, Bing, Sogou).
- **Context chunks**: `--chunk-size N` adds heading-aware `chunks` to fetch and
  clean output, so an agent can read long pages section by section.
- **HTTP cache**: `--cache --cache-ttl N --cache-dir DIR` reuses polite GET
  responses; `cached: true` is reported in the record.
- **Playwright controls**: `--wait-for SELECTOR` and `--scroll N` for lazy or
  delayed content.
- **Security**: all XML goes through a DOCTYPE/ENTITY guard that uses
  `defusedxml` when available; Office ZIP containers have entry-count and
  expansion limits.
- **Multi-host adaptation**: `AGENTS.md` is the generic agent contract, with
  matching rule files for Cursor, Windsurf, Cline, Continue, Roo Code and
  GitHub Copilot. `install.py` writes project- or user-scoped rules in one run.
- **Packaging**: root `package.json`, `index.js` and `cordis.patch.yml` cover
  npm and dsh; `commands/fetch.md`, `surf.md`, `scholar.md` and `map.md` expose
  the actions as plugin commands.
- **Bilingual documentation**: `README.md` (English) and `README_zh.md`
  (Chinese) mirror each other section for section, with the same three-method
  installation guide, quick start, requirements, repository tree, test summary,
  limitations, issue rules, trademark notice and licence. All documents are
  emoji-free.
- **Tests**: 115 tests, including installer coverage and host-rule and
  disclaimer checks.

### Fixed

- **Trafilatura cross-document deduplication**: extraction previously ran with
  `deduplicate=True`, whose process-global cache silently removed sentences
  seen on an earlier page. Long agent sessions could lose a page's opening
  paragraph. Deduplication is now disabled across calls.
- Sitemap `<loc>` elements were not mapped to the `url` field.
- RSS/XML payloads no longer trigger the HTML dynamic-rendering heuristic or
  BeautifulSoup's XML warning.

### Changed

- Version 1.0.0 across all platform manifests, `SKILL.md` and the CLI
  User-Agent.
- `install.py --global` appends a marked block to `~/.claude/CLAUDE.md` instead
  of replacing the user's global instructions.
- Documentation presents web-forager as an independent plugin; the `--root`
  output is described as a four-zone workspace without third-party branding.

## 0.2.0 — 2026-11-06

- 360/Bing/Sogou search with automatic merge and dedupe.
- Optional PDF extraction through `pypdf` (exit code 7 when absent).
- `--action surf` with ranked link BFS and resumable `--session`.
- `--agent` OpenCLI-style success/error envelope.

## 0.1.0 — 2026-11-06

- Initial clean-room fetcher: robots.txt, polite rate limiting, HTML → Markdown,
  metadata, tables, optional Playwright and a Bilibili adapter.
- Standalone packaging for Claude Code, Codex, CodeBuddy and DSH, plus
  four-zone `--root` workspace integration.
