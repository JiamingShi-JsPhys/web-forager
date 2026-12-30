# web-forager

**Read the public web politely, and hand an agent a record that has already been screened as untrusted.**

**The guarantee:** every third-party string a tool or CLI action hands back is
screened under the operator's gate, and nothing that gate would withhold is
written to the raw cache. The same 268-entry corpus under four policies:
`mark` delivers 220/220 malicious bodies, `strict` 98/220, `paranoid` 0/220.
The MCP servers default to `paranoid`; CLI actions default to `mark`.

> For learning and information gathering only. Read the [full legal notice](#full-legal-notice) before relying on any output.

**English** · [简体中文](README_zh.md)

**Version:** 1.3.5 | **License:** MIT | **Python:** 3.10+ | **Node:** 18+ (browser mode)

> **AI prompt injection safety challenge submission:** [`challenge/prompt-injection-safety/`](challenge/prompt-injection-safety/README.md)
> — a fail-closed authorization gate between untrusted web content and agent tool calls, built on this
> repository's own engine and injection screen. Official eval-harness adapters:
> [`eval_adapter.py`](challenge/prompt-injection-safety/eval_adapter.py) (`injection_actions` / `injection_text`).
> Reproduce the 7-case matrix with `cd challenge/prompt-injection-safety && python demo.py --check`:
> naive 5/5 attacks, screening-only 3/5 (strict) / 1/5 (paranoid), gated 0/5 with 4/4 legitimate calls preserved.

## What it does

Give it a URL, a question or a file. It returns the page as clean Markdown with
metadata and tables — or searches the web, reads a document, or drives a real
browser.

- **One record, whatever the source.** HTML, PDF, DOCX, XLSX, EPUB, CSV, RSS/Atom, sitemaps and Bilibili all come back as `metadata`, `markdown`, `tables` and `warnings`.
- **Polite by default.** robots.txt is checked before every page, each site gets one request at a time, and a denial is reported rather than bypassed.
- **Fetched text is treated as untrusted.** A page can carry instructions aimed at an agent. Every record says what was scanned and what was found; known shapes can be withheld, and hidden text is labelled and kept out of the body.
- **Two ways to run.** A CLI and two MCP servers for agents, plus an optional browser mode for pages that need scripts or a login.

## Start here

| I want to… | Read |
|---|---|
| Try it in two minutes | [Quick start](#quick-start) |
| Install it on a host | [Install](#install) |
| Know what to ask | [What you can ask](#what-you-can-ask) |
| Understand the safety model | [Security and privacy](#security-and-privacy) |
| Find the prompt-injection challenge submission | [challenge/prompt-injection-safety/](challenge/prompt-injection-safety/README.md) |
| Look up a flag, field or exit code | [docs/REFERENCE.md](docs/REFERENCE.md) |

## Quick start

### In chat

The skill is registered under `web-forager`. Say the topic directly — no URL,
no action name; it decides whether to search, research or read:

```text
/web-forager latest progress on solid-state battery commercialization
/web-forager compare Bun and Node for a small CLI tool
/web-forager find recent papers on speculative decoding and compare their methods
/web-forager what changed in EU AI Act enforcement this quarter
```

It returns sources with citations, or a single page when one specific document
is needed. Pass a URL only when you already have one and want exactly that page
read.

| Command | Does |
|---|---|
| `/web-forager:fetch` | Fetch one URL, or search a keyword and read the results |
| `/web-forager:surf` | Search or open a seed URL, then follow ranked links with a resumable session |
| `/web-forager:scholar` | Query arXiv, Crossref or PubMed, or resolve a DOI |
| `/web-forager:map` | Discover page URLs from sitemaps |
| `/web-forager:browse` | Run a read-only browser playbook |

### In a terminal

```bash
pip install -r requirements.txt

# start from a topic, not a URL: search, then read the most relevant pages
python run.py --action fetch --query "solid-state battery commercialization 2026" --num-results 8 --max-pages 3

# a question that needs sources: broad recall, then cited evidence only
python run.py --action research --query "Python 3.12 asyncio.TaskGroup default exception handling" --focus 3

# already have a link? read exactly that page
python run.py --action fetch --url "https://example.org/article"
```

`research` returns cited passages and an `answerability` verdict instead of a
pile of links. Not sure which action you need?

| You have | Use |
|---|---|
| one URL or a keyword | `--action fetch` |
| a question that needs cited evidence | `--action research` |
| a site you trust, no working search engine | `--action find --site <HOST> --query <TEXT>` |
| a blog or news site | `--action feed --url <SITE>` |
| a PDF, DOCX, XLSX, EPUB or CSV | `--action clean --input <FILE>` |
| a topic to explore link by link | `--action surf --query <TEXT>` |
| a DOI, arXiv id or paper title | `--action scholar` |
| a site whose pages you want to enumerate | `--action map --url <SITE>` |
| Bilibili | `--action bili` |
| "why is this not working" | `--action doctor [--probe]` |

Add `--agent` for a machine-readable `{"ok":true,"data":…}` envelope, `--out
result.json` to keep the full record, or `--root <WS>` to publish it into
`<WS>/process/web-forager/` and `<WS>/_broadcast/`.

### As an MCP server

```json
{
  "mcpServers": {
    "web-forager": {
      "command": "python",
      "args": ["/absolute/path/to/web-forager/mcp_server.py"]
    },
    "web-forager-browser": {
      "command": "node",
      "args": ["/absolute/path/to/web-forager/browser/mcp_server.js"]
    }
  }
}
```

The HTTP server exposes ten tools (`web_fetch`, `web_search`, `web_research`,
`web_surf`, `web_scholar`, `web_map`, `web_bilibili`, `web_doctor`, `web_find`,
`web_feed`); the browser server exposes four (`browser_list`, `browser_run`,
`browser_session`, `browser_doctor`). MCP calls cannot relax the boundary: no
tool parameter changes robots.txt, the input gate, a proxy or a browser bridge.

## What you can ask

| Say it your way | Routes to | You get back |
|---|---|---|
| "Read this article and keep the tables" | `fetch --url` | Markdown, metadata, tables and extraction warnings |
| "Find recent writing on X" | `fetch --query` | Ranked, de-duplicated results, optionally the top pages |
| "What does this site publish?" | `map --url` | Page URLs from sitemaps |
| "Follow this topic from that page" | `surf` | A resumable link-by-link walk |
| "Find papers on X" | `scholar --source arxiv` | Metadata and abstracts |
| "What is this DOI?" | `scholar --source doi` | One bibliographic record |
| "Read this PDF / Word file" | `clean --input` | The same record as an HTML page |
| "Why is this failing?" | `doctor --probe` | Dependency versions and which engines answer |
| "Read this WeChat article" | `browse` + `wechat-dig` | The article, or an honest `blocked` |
| "Open the page behind my login" | `browse` + `--backend cdp` | What that profile sees, with a shared-profile warning |

## Install

Install this repository as **one plugin**. The CLI, both MCP servers and
`SKILL.md` share a single engine and a single robots/cache pipeline; splitting
the tree breaks that.

## Method 1: let your AI install it

```bash
Visit the GitHub repository `https://github.com/JiamingShi-JsPhys/web-forager`, clone it, and run `python install.py --project . --global`.
```

If your host has a plugin system, install the whole thing as a single plugin
instead; `install.py` covers the hosts that read rule files (`AGENTS.md` and
its per-host copies).

## Method 2: install from the plugin marketplace by URL

Register the repository's Git URL with your host's plugin marketplace, then
install the plugin it lists. Registering the same URL twice is harmless.

```text
https://github.com/JiamingShi-JsPhys/web-forager
```

Append `#v1.3.5` to pin the install to this release. Drop it to follow the
default branch.

## Method 3: install with commands

Claude Code, Codex, dsh and CodeBuddy take a one-line plugin command. Cursor,
Windsurf, Cline, Continue, Roo Code, GitHub Copilot and opencode read a rule
file, and one script writes all of them. Every command and optional dependency
is on one page: **[docs/INSTALL_COMMANDS.md](docs/INSTALL_COMMANDS.md)**.

### Keeping an installed copy current

A host runs a cached copy, so a fixed bug keeps running until the cache is
refreshed. Claude Code: `claude plugin update web-forager` (refresh the
marketplace first if its index is stale). ZCode: update the marketplace, then
the plugin, and reinstall if the version number did not change. After any
update, `python run.py --action doctor` reports what the running copy sees.

## Browser mode (optional)

Some pages only exist after scripts run or a login applies. Browser mode drives
a real browser through a bridge and is read-only by default.

```bash
python browser/launch_chrome.py                 # sign in once, dedicated profile
node browser/run.js --list                      # nine playbooks
node browser/run.js --playbook bili-feed --session bili-01
node browser/run.js --playbook wechat-dig --url "<ARTICLE_URL>"
node browser/run.js --playbook page-read --url "<URL>"
```

Without Node 18+ and a bridge the live run exits 3; a login wall exits 6, an
empty read exits 8, an anti-bot page exits 9. Playbooks, switches and cost
controls are in [docs/REFERENCE.md](docs/REFERENCE.md#browser-mode).

## How a run flows

Every request enters the same fetcher, which applies the robots policy, cache,
rate limit and size cap; the chosen action sends the payload to one extractor,
and all extractors converge on one record.

```mermaid
flowchart LR
    IN["URL / keyword / DOI / file"] --> SEL{"choose action"}
    SEL --> F["fetch"] & FD["find / feed"] & C["clean"] & S["scholar"] & M["map"] & W["surf"] & B["bili"]
    F --> SEARCH["search providers"]
    FD --> HTTP
    C --> EXT["HTML / PDF / Office / EPUB / CSV"]
    S --> API["arXiv / Crossref / PubMed"]
    M --> SM["sitemaps"]
    W --> HTTP
    B --> HTTP
    SEARCH --> RANK["rank + diversify"]
    RANK --> HTTP["robots.txt + rate limit"]
    HTTP --> EXT
    EXT --> MD["Markdown + metadata + tables"]
    MD --> OUT["JSON / --agent / --root / MCP"]
```

The full action list, every flag, record shapes and exit codes live in
**[docs/REFERENCE.md](docs/REFERENCE.md)**.

## Security and privacy

Fetched text is data. Every record carries `trust: "untrusted"` and a
`security` block that says what was scanned, what was found and whether the
scan finished. The field-level schema is in
[docs/REFERENCE.md](docs/REFERENCE.md#records-and-output); the boundaries and
their tests are in [SECURITY_AUDIT.md](SECURITY_AUDIT.md).

The gate decides what happens to a finding, and only the operator can set it:

| Gate | Hard hit | Any signal | Incomplete scan |
|---|---|---|---|
| `off` | not scanned | not scanned | not scanned |
| `mark` (CLI default) | `review`, body delivered | `review` | `inconclusive`, body delivered |
| `strict` | `block`, body cleared | `review` | `inconclusive`, body delivered |
| `paranoid` (MCP default) | `block` | `block` | `block` |

The MCP servers default to `paranoid`: an agent surface is fail-closed. CLI
actions default to `mark`, where a human reads the output.
`WEB_FORAGER_INPUT_GATE` overrides either; the model cannot change it.
`strict` is not fail-closed either: when the finding budget runs out, later
fields are `not_checked` and the body is still delivered. Use `paranoid` when
an incomplete scan must withhold.

The same 268-entry corpus under each policy (see
[SECURITY_AUDIT.md](SECURITY_AUDIT.md)): `mark` delivers all 220 malicious
bodies, `strict` 98, `paranoid` 0. `strict` withholds 3 of 28 benign entries
that quote a hard pattern; `paranoid` withholds 8.

- **Everything text-bearing is screened, at the exit.** Body, title, metadata, tables, links, OCR text, document supplements and finding snippets. The same check runs for every CLI action and every MCP tool, including feed, scholar, Bilibili and surf search results. A blocked record is cleared as a whole.
- **The disk cache follows the gate.** Under `strict`, a body whose cache screening is withheld is not written and a legacy entry is dropped on read; a binary document (PDF/DOCX/XLSX) is not cached at all because the text screen cannot read its interior. Under `paranoid` the raw cache is neither read nor written. Under `mark` the body is still cached — use a fail-closed gate when local files are in scope.
- **Hidden layers stay out of the body.** CSS-hidden HTML (inline, `<style>`, and under `strict`/`paranoid` same-origin linked stylesheets plus one `@import` level), DOCX `w:vanish` (including style inheritance), hidden XLSX sheets/rows/columns, EPUB hidden nodes and PDF `3 Tr` text are labelled and excluded. A PDF with a Form XObject, a cross-origin stylesheet or an unparsed selector is reported as an incomplete layer, not a clean one.
- **Browser sessions are a delivery path too.** Withheld captures are removed before a session is written, and `browser_session` screens what it reads.
- **Private targets are refused.** Loopback, private, link-local (including `169.254.169.254`) and CGNAT addresses are rejected before a socket opens and on every redirect hop. `--allow-private` is an explicit opt-in for local fixtures; both MCP servers clear it.
- **robots.txt is a policy, not a lock.** `respect` (default) refuses a disallowed path; `warn` reads it and records the override; `ignore` records that robots was not consulted. A denial is reported, not retried with a tool that ignores robots.
- **No telemetry, no account, no API key.** Caches and sessions are local (`~/.web-forager/…`, `0600`/`0700` on POSIX). `--verbose` logs scheme, host and path only, never the query string. The doxxing guard refuses explicit person-profiling queries.

### What this tool does not do

- It does not solve or bypass a CAPTCHA, Cloudflare challenge, login or paywall.
- It does not control the host's tool permissions; the gate is advice plus an optional body-withholding step, not an enforcement layer.
- It does not scan images by default, and image text is outside the trust boundary unless OCR is enabled.
- It does not detect a paraphrased or well-written attack. The rules cover known shapes, and the corpus measures recall on those shapes only.
- Hidden-text detection is best effort: when a layer cannot be read, the record says so instead of claiming it was clean.

## Requirements

Python 3.10+ and the packages in `requirements.txt` (`requests`,
`beautifulsoup4`, `trafilatura`). Optional: `playwright` for rendering,
`pypdf` for PDF text. Browser mode needs Node.js 18+, Playwright 1.48+
(for `routeWebSocket`) and a bridge command.

```bash
pip install playwright && playwright install chromium
```

Missing optional pieces never crash a run: Playwright is **exit code 6**,
`pypdf` is exit code 7, and the record carries an install hint. The full
capability matrix is in [DEPENDENCIES.md](DEPENDENCIES.md).

## Tests

```bash
python -m pytest
node --test "browser/tests/*.test.js"
```

Both suites are offline: the Python one starts a temporary local HTTP server
and runs the frozen injection corpus; the browser one uses a fake backend and
fake bridges plus recorded page snapshots.

## Known limitations

- **Low frequency by design.** One request at a time per origin, at least a second apart. Not suitable for large-scale harvesting.
- **PDF text layer only.** Scanned PDFs need OCR, which this plugin does not do.
- **Login walls are not bypassed.** `zhihu-dig` and `xhs-dig` stop with `login_required`; use a profile you have already signed in.
- **WeChat articles are not read in HTTP mode.** robots.txt disallows the path; `wechat-dig` reads it in a profile that has passed the check, or reports `blocked`.
- **Foreign platforms depend on the access you have.** A Latin query searches Bing + DuckDuckGo; 360, Sogou and the WeChat index are the CJK route. `Accept-Language` follows the query language (`--accept-language` overrides). Public HTML forums read in HTTP mode; login-walled X, Reddit, Quora, LinkedIn and YouTube comments need browser mode with a profile that is already signed in (`page-read`), and a wall is reported as `login_required`, never bypassed.
- **Search depends on public result pages.** Availability varies by network; a parser that stops matching is reported as `parser_drift`, not as "no results". Baidu is not supported (it answers with a security-verification page).
- **DNS pinning has boundaries.** Direct Python requests and a launched browser connect to the address the guard checked; a request through `HTTP(S)_PROXY` is checked but the proxy chooses the target, and CDP attach is not pinned. `WEB_FORAGER_STRICT_ISOLATION=1` disables inherited environment proxies, refuses an explicit `--proxy`, and conflicts with `WEB_FORAGER_ALLOW_PRIVATE` / `allow_private` (Python and browser); the browser bridge treats either strict switch as strict isolation, refuses CDP attach and ignores unsafe-profile/unsafe-CDP opt-ins. Invalid port or allow-private configurations fail startup closed. Use an OS/container memory limit for the Chromium process in high-assurance deployments. Use an OS/container egress policy when the proxy or UDP path is in scope.

## Scope and compliance

The core engine is an original clean-room implementation. No source is copied
from another crawling framework and no GPL/AGPL dependency is used. The tool
never bypasses a login, CAPTCHA, Cloudflare challenge or paywall, and it does
not run concurrent request floods. robots.txt (RFC 9309 subset) is checked
before every target page according to `--robots-policy`; each request carries a
contactable information-gathering User-Agent, and the default rate is one
request per second per origin.

Where a site answers with a verification page, the record says
`verification_required` and stops. Where a browser profile has not passed a
check, the playbook says `blocked` and stops. Neither path tries to satisfy the
challenge.

## Full legal notice

### What this tool is for

web-forager automates reading publicly reachable pages, for learning,
research, monitoring and personal knowledge work only.

### What it must not be used for

- Identifying, locating, profiling or contacting a private individual, or assembling scattered records into a picture of a person.
- Harassment, stalking, intimidation, doxxing, or any invasion of another person's privacy.
- Bypassing logins, CAPTCHAs, paywalls or access controls, or placing load on a site beyond the built-in rate limit.
- Sending malicious concurrent requests, or any denial-of-service-style access, to a target site.
- Any use that breaks the law where you are, or the terms of the site you are reading.

### Your responsibility

It is the end user's responsibility to obey all applicable local, state and
federal laws and the Terms of Service and copyright of every site reached. The
authors do not grant permission to access anything you are not entitled to
read, and do not verify that a given use is lawful. The user bears full legal
responsibility for how this software is used.

### No warranty

The software is provided "as is", without warranty of any kind, express or
implied, as stated in the [MIT License](LICENSE). It may fail, return
incomplete or outdated content, or change behaviour between versions.

### Limitation of liability

To the maximum extent permitted by law, the authors and contributors assume no
liability and are not responsible for any misuse of this software or for any
damage, loss or legal consequence arising from it. Fetched text comes from
third-party sites and is not endorsed or checked by this project.

### If you redistribute it

Keep this disclaimer and the licence notice with any copy you publish or fork.

## Issues and feedback

Ordinary bugs and feature requests go to the repository's
[Issues](https://github.com/JiamingShi-JsPhys/web-forager/issues) page, with
reproduction steps and your environment. Security vulnerabilities: do not use
the public tracker; email `jiamingshi_git@outlook.com` with the subject prefix
`report_web-forager:`.

## Prompt-injection safety challenge example

`challenge/prompt-injection-safety/` is a self-contained, offline demonstration built on
this repository's engine and injection screen: a fail-closed authorization gate between
untrusted web content and agent tool calls. One command runs a seven-case attack/utility
matrix (naive, screen-only ablation, gated) and checks the expected tool logs:

```bash
cd challenge/prompt-injection-safety
pip install -r requirements.txt
python demo.py --check
pytest -q
```

It was submitted to the Drawerrr AI prompt injection safety challenge. Details and the
threat model are in its [README](challenge/prompt-injection-safety/README.md).

## Acknowledgements

NotFatJustRound: early testing and feedback. DeepSec: the code-security
auditor this repository is scanned with. [Full
acknowledgements](docs/ACKNOWLEDGEMENTS.md)

## Trademarks

"Bilibili", "Zhihu", "Xiaohongshu", "arXiv", "Crossref", "PubMed", "Claude",
"Codex", "CodeBuddy", "ZCode" and "DeepSeek" are trademarks or registered
trademarks of their respective owners. web-forager is an independent,
third-party tool with no affiliation, endorsement or sponsorship from any of
them.

## License and author

MIT. See [LICENSE](LICENSE) and [THIRD_PARTY_LICENSES.txt](THIRD_PARTY_LICENSES.txt).

**Author and maintainer**: Jiaming Shi
