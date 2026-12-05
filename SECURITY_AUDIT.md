# Security audit — 1.3.3

**Date:** 2026-12-05  
**Baseline:** the final `1.3.3` tree, consolidating the `1.3.3-beta` through
`1.3.3-beta.4` reviews and the two gaps found in the beta.4 review  
**Scope:** every delivery path in the repository — HTTP fetch, the Python and
Node MCP servers, browser playbooks, PDF, DOCX, XLSX, EPUB, RSS/Atom, the
scholarly APIs and Bilibili.

This file records what changed, where it is implemented, which test pins it,
and which boundaries remain. It is not a claim that the screen catches every
attack; it is a map from a security promise to the code and the test that
support it.

## Fixed in this version

| Finding | Implementation | Pinned by |
|---|---|---|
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

## Residual boundaries

These are known and documented; they are not silent.

- **PDF Form XObject state is reported, not isolated.** The splitter tracks
  `Tr` and `q`/`Q` inside a content stream, but pypdf reuses the visitor across
  Form XObject boundaries. A PDF containing a form reports
  `form_xobjects > 0` and `checked: false`; the record is `inconclusive` and
  `paranoid` withholds it. The state itself is still not isolated.
- **External stylesheets are not fetched.** HTTP mode reports them and marks
  the record `partial`. Browser mode reads the accessibility tree, which uses
  computed styles, so the same page can be complete there.
- **Images and other visual content** are outside the text screen unless OCR
  is explicitly requested with a backend installed. A multimodal host must
  treat images as uninspected input.
- **Detection is not exhaustive.** The rules and the optional semantic
  classifier cover known shapes. A fluent, novel rewrite can pass. The design
  goal is that a miss stays data: `trust: "untrusted"`, provenance, coverage
  and the gate decide what the host receives.
- **Strict is not the fail-closed policy.** `strict` withholds only on a hard
  rule. `paranoid` is the fail-closed policy and remains an operator choice
  (`WEB_FORAGER_INPUT_GATE`), never an MCP parameter. The default is `mark`, so
  installing the tool does not enable withholding by itself.

## Verification

```bash
python -m pytest                      # 570 collected: 567 passed, 3 skipped
node --test "browser/tests/*.test.js" # 108 passed
python run.py --action eval-injection # 268/268, 0 partial, 0 benign withheld
```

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
