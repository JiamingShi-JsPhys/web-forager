# Security policy

web-forager reads public web pages and hands the result to an agent. It treats
every fetched string as untrusted data: the delivery gate screens the whole
record (body, metadata, tables, links, JSON keys, warnings and error text) under
the operator's gate and withholds the payload when the gate requires it.

## Reporting a vulnerability

Open a private security advisory on GitHub:
<https://github.com/JiamingShi-JsPhys/web-forager/security/advisories/new>

Do not open a public issue for a delivery-boundary bypass, a gate escape, a
robots/SSRF bypass, or a cache/session leak. Include the version, the gate, a
minimal payload and the observed output.

## Scope

- the Python and Node delivery gateways (`scripts/delivery.py`,
  `browser/lib/untrusted.js`) and both MCP servers;
- the HTTP fetch path, the browser playbooks and the bridge;
- the on-disk cache and session files;
- the robots.txt and private-address boundaries.

The technical audit, the measured gate matrix and the residual boundaries are
in [`SECURITY_AUDIT.md`](SECURITY_AUDIT.md). The project does not bypass
logins, paywalls or anti-bot checks, and does not collect personal data.

## Supported versions

Security fixes land on the current stable line. The latest stable release
is `1.3.5`, carrying the delivery gate, strict network isolation, DNS pinning,
shared browser egress policy and the authorization-gate hardening. New work is
developed through pre-releases before the next stable release.
