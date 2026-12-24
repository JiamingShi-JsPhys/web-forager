"""web-forager — clean-room web fetching and cleaning engine.

Design notes
------------
This module is an original implementation written from scratch.  It borrows no
source code from Crawlee, Scrapy, or any other crawling framework.  Only general
ideas are reused (politeness delay, a robots-policy cache, an extraction
pipeline); every line below was written for this plugin.

Permitted third-party packages
------------------------------
    requests        Apache-2.0
    beautifulsoup4  MIT
    trafilatura     Apache-2.0   (preferred extractor, optional at runtime)
    playwright      Apache-2.0   (optional, dynamic rendering only)

No GPL / AGPL dependency is used.

Compliance
----------
* robots.txt is always consulted before fetching a target page (RFC 9309
  matching: longest rule wins, ``*`` wildcard, ``$`` end anchor, UA groups).
* Every request carries an explicit information-gathering User-Agent.
* Requests are rate-limited per host; the default delay is one second.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import html as html_lib
import ipaddress
import json
import math
import os
import random
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

import requests
from urllib3.util import parse_url as _parse_url
from bs4 import BeautifulSoup
from bs4.element import NavigableString, Tag

from . import delivery, untrusted

__version__ = "1.3.5"

DEFAULT_USER_AGENT = (
    f"WebForager/{__version__} (Information Gathering; "
    "+https://github.com/JiamingShi-JsPhys/web-forager)"
)

DISCLAIMER = (
    "本插件仅供学习与信息收集使用。使用者需遵守目标网站的 Terms of Service 及相关版权法律。"
    "禁止用于恶意并发攻击。严禁收集、聚合或推断特定自然人的个人信息，或将其用于人肉搜索、骚扰、跟踪等侵害他人隐私的活动；此类用法产生的法律责任由使用者自行承担。"
)

# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class WebForagerError(Exception):
    """Base class for all engine errors."""


class InvalidURLError(WebForagerError):
    """The supplied URL is missing, malformed, or uses a forbidden scheme."""


class RobotsDenied(WebForagerError):
    """robots.txt forbids fetching this URL."""


class FetchError(WebForagerError):
    """Network failure, non-success status, or unsupported content type."""

    def __init__(self, message: str, status: Optional[int] = None) -> None:
        super().__init__(message)
        self.status = status


class PinningUnavailable(FetchError):
    """The installed urllib3 cannot be told which address to connect to.

    A request that must be pinned fails instead of falling back to a second,
    unchecked DNS answer.
    """


class SearchParseDrift(WebForagerError):
    """An engine answered with a real page the parser could no longer read.

    Distinguished from an empty answer: the response was large and did not say
    "no results", yet every selector missed. That is almost always markup that
    changed, and it should be reported as a parser problem, not silently as a
    thin topic.
    """


class NotFoundError(WebForagerError):
    """The remote service answered that the requested identifier is unknown."""


class ExtractionError(WebForagerError):
    """No readable content could be extracted from the document."""


class VerificationRequired(WebForagerError):
    """The site answered with a verification or anti-bot page, not content.

    HTTP mode cannot pass these interstitials: doing so would mean solving a
    challenge, which this tool does not do.  Browser mode may succeed when the
    page is readable in a real profile that has already passed verification.
    """


class RenderUnavailable(WebForagerError):
    """Dynamic rendering was requested but Playwright is not usable."""


class PdfUnavailable(WebForagerError):
    """PDF support was requested but pypdf is not usable."""


class PdfExtractionError(WebForagerError):
    """The PDF could not be parsed or contained no text."""


class ProhibitedQuery(WebForagerError):
    """The query asks to identify a private person and is refused."""


class BudgetExceeded(WebForagerError):
    """The action used its whole wall-clock budget and stopped.

    A search can fan out across several engines, redirects and retry/back-off
    sleeps; without an absolute deadline one slow origin can hold a tool call
    open far past the point where the caller would rather have a partial
    answer.  The entry points set ``FetchConfig.deadline``; every request is
    clamped to the time left.
    """


def parse_xml(text: str) -> ET.Element:
    """Parse untrusted XML without XXE or entity-expansion risk.

    ``defusedxml`` is used when it happens to be installed; otherwise the
    input is rejected outright if it declares a DOCTYPE or an ENTITY, which
    blocks both external entities and billion-laughs expansion.
    """

    if "<!ENTITY" in text:
        raise FetchError("refusing XML with ENTITY declarations")
    # An external DTD is harmless here (defusedxml forbids external entities;
    # stdlib ElementTree never fetches the DTD), but an internal subset can
    # declare entities, so only a bare DOCTYPE is stripped.
    doctype = re.search(r"<!DOCTYPE[^>]*>", text, re.I | re.S)
    if doctype:
        if "[" in doctype.group(0):
            raise FetchError("refusing XML with an internal DTD subset")
        text = text.replace(doctype.group(0), "", 1)
    try:
        import defusedxml.ElementTree as DefusedET  # type: ignore
    except ImportError:
        DefusedET = None  # type: ignore[assignment]
    if DefusedET is not None:
        try:
            return DefusedET.fromstring(text)
        except Exception as exc:
            raise FetchError(f"refusing unsafe XML: {exc}") from exc
    try:
        return ET.fromstring(text)
    except ET.ParseError as exc:
        raise FetchError(f"cannot parse XML: {exc}") from exc


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def _allow_private_from_env() -> bool:
    """Local fixtures and trusted intranet tools set WEB_FORAGER_ALLOW_PRIVATE=1."""

    return os.environ.get("WEB_FORAGER_ALLOW_PRIVATE", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def _query_robots_from_env() -> str:
    """User-level policy for query endpoints (search, scholarly APIs).

    This is deliberately an environment/CLI decision, not an MCP parameter:
    a fetched page must never be able to turn robots off for the agent.
    """

    value = os.environ.get("WEB_FORAGER_QUERY_ROBOTS", "warn").strip().lower()
    return value if value in ("respect", "warn", "ignore") else "warn"


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def _strict_isolation() -> bool:
    """High-security deployment: end-to-end target pinning only.

    ``WEB_FORAGER_STRICT_ISOLATION=1`` disables inherited environment proxies
    and refuses an explicit ``--proxy``, because an external proxy chooses the
    target address itself and breaks the DNS pin.  The browser bridge honours
    the same switch for CDP attach and profile audits.
    """

    return os.environ.get("WEB_FORAGER_STRICT_ISOLATION", "").strip() == "1"


def _allow_private_strict_conflict(allow_private: bool) -> bool:
    return bool(allow_private) and _strict_isolation()


def _assert_strict_isolation_allows_private(allow_private: bool) -> None:
    if _allow_private_strict_conflict(allow_private):
        raise ValueError(
            "WEB_FORAGER_STRICT_ISOLATION=1 conflicts with "
            "WEB_FORAGER_ALLOW_PRIVATE / allow_private: strict isolation "
            "requires public-address checking and DNS pinning; unset the "
            "private opt-in or disable strict isolation"
        )


def _ocr_from_env() -> bool:
    """Optional OCR.  Operator setting only; never an MCP parameter."""

    return _env_flag("WEB_FORAGER_OCR")


def _semantic_model_from_env() -> str:
    return os.environ.get("WEB_FORAGER_SEMANTIC_MODEL", "").strip()


def _semantic_url_from_env() -> str:
    return os.environ.get("WEB_FORAGER_SEMANTIC_URL", "").strip()


def _accept_language_from_env() -> str:
    return os.environ.get("WEB_FORAGER_ACCEPT_LANGUAGE", "").strip()


DEFAULT_ACCEPT_LANGUAGE = "en-US,en;q=0.9,zh-CN;q=0.8"
CJK_ACCEPT_LANGUAGE = "zh-CN,zh;q=0.9,en;q=0.8"


@dataclass
class FetchConfig:
    """Runtime knobs for one CLI invocation."""

    user_agent: str = DEFAULT_USER_AGENT
    timeout: float = 20.0
    retries: int = 2
    delay: float = 1.0
    max_bytes: int = 8 * 1024 * 1024
    max_chars: int = 20_000
    respect_robots: bool = True
    # respect: refuse a disallowed path; warn: read it and mark the record;
    # ignore: do not consult robots.txt (same as respect_robots=False).
    robots_policy: str = "respect"
    render: str = "auto"          # auto | never | always
    include_tables: bool = True
    keep_links: bool = False
    include_images: bool = False
    max_pages: int = 3
    num_results: int = 8
    verbose: bool = False
    extract_links: bool = False
    max_links: int = 20
    follow: str = "same-site"      # same-site | all | none
    search_engine: str = "auto"
    # Query interfaces (search engines, scholarly APIs) have their own policy.
    # warn reads a disallowed endpoint and records the override; respect
    # refuses it; ignore skips the check. MCP never lets the model choose.
    query_robots: str = field(default_factory=_query_robots_from_env)
    search_pages: int = 1
    # Engines are different hosts, so they may run at once without breaking the
    # per-origin delay. Set False for a strictly serial diagnostic run.
    parallel_engines: bool = True
    cache: bool = False
    cache_ttl: int = 3600
    cache_dir: str = ""
    chunk_size: int = 0
    wait_for: str = ""
    scroll: int = 0
    proxy: str = ""               # http(s) proxy for every request; "" uses the environment
    # Refuse private/loopback/link-local targets unless the caller opts in.
    allow_private: bool = field(default_factory=_allow_private_from_env)
    # off | mark | strict: what to do with instruction-shaped page text.
    input_gate: str = "mark"
    # Optional JSONL audit trail (one line per page, never the body).
    audit_log: str = ""
    # Optional OCR of extracted images; off unless the operator opts in and
    # the backend is installed.
    ocr: bool = False
    # Optional semantic classifier.  Both are operator settings, never MCP
    # parameters.
    semantic_model: str = ""
    semantic_url: str = ""
    # Absolute ``time.monotonic()`` deadline for the whole action, set by the
    # entry point.  0 means no wall-clock budget.  Every request is clamped to
    # the time left, so a trickling origin or a long retry/back-off chain
    # cannot hold a tool call open past the action's budget.
    deadline: float = 0.0
    # Fetch same-origin <link rel="stylesheet"> (and one @import level) so the
    # hidden-CSS layer can be checked instead of reported incomplete.  Only
    # consulted under strict/paranoid; mark/off skip the extra requests.
    fetch_stylesheets: bool = True
    # Accept-Language for every request in this action.  Empty means "follow
    # the query language" at the entry point (see accept_language_for_query).
    accept_language: str = ""

    @property
    def effective_robots_policy(self) -> str:
        """The policy name recorded in ``compliance`` and in warning text.

        ``respect_robots=False`` is the older spelling of ``ignore``; both are
        reported under the same name so a record never mislabels the policy it
        actually used.
        """

        return self.robots_policy if self.respect_robots else "ignore"

    def validate(self) -> None:
        if self.render not in ("auto", "never", "always"):
            raise ValueError("render must be auto, never or always")
        if self.robots_policy not in ("respect", "warn", "ignore"):
            raise ValueError("robots_policy must be respect, warn or ignore")
        if self.query_robots not in ("respect", "warn", "ignore"):
            raise ValueError("query_robots must be respect, warn or ignore")
        if self.input_gate not in ("off", "mark", "strict", "paranoid"):
            raise ValueError("input_gate must be off, mark, strict or paranoid")
        if self.follow not in ("same-site", "all", "none"):
            raise ValueError("follow must be same-site, all or none")
        if self.search_engine not in SEARCH_ENGINES:
            raise ValueError(
                "search_engine must be one of: " + ", ".join(SEARCH_ENGINES)
            )
        if self.timeout <= 0:
            raise ValueError("timeout must be positive")
        if self.deadline < 0:
            raise ValueError("deadline must be >= 0")
        if self.delay < 0:
            raise ValueError("delay must be >= 0")
        if self.max_chars < 0:
            raise ValueError("max_chars must be >= 0")
        if self.max_pages < 0:
            raise ValueError("max_pages must be >= 0")
        if self.max_links < 1:
            raise ValueError("max_links must be >= 1")
        if self.search_pages < 1:
            raise ValueError("search_pages must be >= 1")
        if self.cache_ttl < 0:
            raise ValueError("cache_ttl must be >= 0")
        if self.chunk_size < 0:
            raise ValueError("chunk_size must be >= 0")
        if self.scroll < 0:
            raise ValueError("scroll must be >= 0")
        if self.proxy and "://" in self.proxy:
            scheme = self.proxy.split("://", 1)[0].lower()
            if scheme not in ("http", "https", "socks5", "socks5h"):
                raise ValueError("proxy must be an http(s) or socks5 URL")
        if self.proxy and _strict_isolation():
            raise ValueError(
                "WEB_FORAGER_STRICT_ISOLATION=1 refuses an external proxy: "
                "the proxy, not this process, would choose the target address"
            )
        _assert_strict_isolation_allows_private(self.allow_private)
        if not self.user_agent or len(self.user_agent) < 8:
            raise ValueError("user_agent must be a descriptive string")


def log(message: str, config: Optional[FetchConfig] = None) -> None:
    """Write a diagnostic line to stderr (never to stdout)."""

    if config is not None and not config.verbose:
        return
    print(f"[web-forager] {message}", file=sys.stderr, flush=True)


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# URL helpers
# ---------------------------------------------------------------------------

_ALLOWED_SCHEMES = ("http", "https")
_FORBIDDEN_PREFIXES = ("javascript:", "data:", "file:", "mailto:", "tel:", "ftp:")


def normalize_url(url: str, base: Optional[str] = None) -> str:
    """Return a canonical absolute http(s) URL or raise InvalidURLError.

    Fragments are dropped, whitespace trimmed, and scheme-less input such as
    ``example.com/page`` is promoted to https.  ``base`` resolves relative
    links found while parsing a page.
    """

    if url is None:
        raise InvalidURLError("URL is required")
    raw = str(url).strip().strip("<>").strip()
    if not raw:
        raise InvalidURLError("URL is empty")
    # urllib3 ends the authority at a backslash; urlsplit does not. The guard
    # and the client would then disagree about the host, so refuse the
    # ambiguous form instead of trying to normalise it.
    if "\\" in raw:
        raise InvalidURLError("backslashes are not allowed in a URL")
    lowered = raw.lower()
    if lowered.startswith(_FORBIDDEN_PREFIXES):
        raise InvalidURLError(f"unsupported URL scheme: {raw.split(':', 1)[0]}")

    if base:
        raw = urllib.parse.urljoin(base, raw)

    parts = urllib.parse.urlsplit(raw)
    if not parts.scheme:
        raw = "https://" + raw.lstrip("/")
        parts = urllib.parse.urlsplit(raw)

    scheme = parts.scheme.lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise InvalidURLError(f"unsupported URL scheme: {scheme}")
    if not parts.netloc:
        raise InvalidURLError(f"URL has no host: {raw}")

    # Normalise default ports and strip fragments.
    netloc = parts.netloc
    if (scheme == "http" and netloc.endswith(":80")) or (
        scheme == "https" and netloc.endswith(":443")
    ):
        netloc = netloc.rsplit(":", 1)[0]

    path = parts.path or "/"
    rebuilt = urllib.parse.urlunsplit((scheme, netloc, path, parts.query, ""))
    return rebuilt


def origin_of(url: str) -> str:
    """Return ``scheme://host[:port]`` for rate limiting and robots lookup."""

    parts = _parse_url(url)
    scheme = (parts.scheme or "https").lower()
    host = parts.host or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = parts.port
    default = 443 if scheme == "https" else 80
    if port and port != default:
        host = f"{host}:{port}"
    return f"{scheme}://{host}"


def absolute_url(href: Optional[str], base: Optional[str]) -> str:
    """Best-effort absolute link; returns '' when it cannot be resolved."""

    if not href:
        return ""
    text = str(href).strip()
    if not text:
        return ""
    lowered = text.lower()
    if lowered.startswith(_FORBIDDEN_PREFIXES):
        return ""
    # Without a base there is nothing to resolve a relative link against.
    if base is None and not (text.startswith("//") or re.match(r"^https?://", text, re.I)):
        return ""
    try:
        return normalize_url(text, base=base)
    except InvalidURLError:
        return ""


# ---------------------------------------------------------------------------
# Private-address guard (SSRF)
# ---------------------------------------------------------------------------

# Loopback, RFC 1918, link-local, CGNAT, documentation, multicast and reserved
# ranges.  ``ipaddress`` flags cover most of them; the explicit list keeps the
# same answer on every supported Python version.
_BLOCKED_NETWORKS = tuple(
    ipaddress.ip_network(cidr)
    for cidr in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.0.0.0/24",
        "192.0.2.0/24",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "240.0.0.0/4",
        "255.255.255.255/32",
        "::/128",
        "::1/128",
        "64:ff9b::/96",
        "64:ff9b:1::/48",
        "100::/64",
        "100:0:0:1::/64",
        "2001::/23",
        "2001:20::/28",
        "2001:db8::/32",
        "2002::/16",
        "3fff::/20",
        "4000::/3",
        "fc00::/7",
        "fec0::/10",
        "fe80::/10",
        "ff00::/8",
    )
)


class UnsafeAddress(InvalidURLError):
    """The URL points at a loopback, private or link-local address."""


def _blocked_ip(ip: Any) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if any(ip in network for network in _BLOCKED_NETWORKS if network.version == ip.version):
        return True
    return bool(
        ip.is_loopback
        or ip.is_link_local
        or ip.is_private
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or (isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local)
    )


def _host_is_local_name(host: str) -> bool:
    host = host.rstrip(".").lower()
    return (
        host == "localhost"
        or host.endswith(".localhost")
        or host.endswith(".local")
        or host.endswith(".internal")
        or host == "metadata.google.internal"
    )


_DNS_TIMEOUT_SECONDS = 5.0
# getaddrinfo has no cancellation. A timed-out worker keeps its slot until the
# resolver returns; the semaphore bounds how many such workers can exist, and
# a full pool fails closed instead of spawning another one.
_DNS_MAX_INFLIGHT = 8
_DNS_BUSY_WAIT_SECONDS = 1.0
_DNS_SLOTS = threading.BoundedSemaphore(_DNS_MAX_INFLIGHT)
_DNS_STATS = {
    "inflight": 0,
    "max_inflight": 0,
    "busy_rejected": 0,
    "timed_out": 0,
    "completed": 0,
}
_DNS_STATS_LOCK = threading.Lock()


def _dns_pool_snapshot() -> dict[str, int]:
    """Diagnostic counters for the bounded DNS worker pool."""

    with _DNS_STATS_LOCK:
        return dict(_DNS_STATS)


def _dns_worker_started() -> None:
    with _DNS_STATS_LOCK:
        _DNS_STATS["inflight"] += 1
        _DNS_STATS["max_inflight"] = max(
            _DNS_STATS["max_inflight"], _DNS_STATS["inflight"]
        )


def _dns_worker_finished() -> None:
    with _DNS_STATS_LOCK:
        _DNS_STATS["inflight"] = max(0, _DNS_STATS["inflight"] - 1)
        _DNS_STATS["completed"] += 1


def _resolve_public_host(host: str, port: int) -> list[Any]:
    """Resolve a hostname with a hard timeout and a bounded worker pool.

    ``socket.getaddrinfo`` has no timeout of its own; on Windows a bad resolver
    can block a request for minutes.  Resolve in a daemon thread and give up
    after ``_DNS_TIMEOUT_SECONDS`` so the SSRF guard itself cannot hang.  A
    name that fails here is denied rather than handed to the HTTP client's
    second, unseen resolver.

    A worker that is still blocked when the deadline passes cannot be killed;
    it keeps its semaphore slot until the resolver returns.  Once all slots are
    held, later lookups are refused with :class:`UnsafeAddress` instead of
    accumulating threads.
    """

    if not _DNS_SLOTS.acquire(timeout=_DNS_BUSY_WAIT_SECONDS):
        with _DNS_STATS_LOCK:
            _DNS_STATS["busy_rejected"] += 1
        raise UnsafeAddress(
            "the DNS resolver is busy; refusing to start another lookup"
        )

    box: dict[str, Any] = {}

    def work() -> None:
        try:
            box["infos"] = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except BaseException as exc:  # reported by the caller
            box["error"] = exc
        finally:
            _DNS_SLOTS.release()
            _dns_worker_finished()

    worker = threading.Thread(target=work, daemon=True)
    _dns_worker_started()
    try:
        worker.start()
    except BaseException:
        _DNS_SLOTS.release()
        _dns_worker_finished()
        raise
    worker.join(_DNS_TIMEOUT_SECONDS)
    if worker.is_alive():
        with _DNS_STATS_LOCK:
            _DNS_STATS["timed_out"] += 1
        raise UnsafeAddress(
            f"DNS for {host} did not answer within {_DNS_TIMEOUT_SECONDS:g}s"
        )
    if "error" in box:
        raise UnsafeAddress(f"cannot resolve {host}: {box['error']}")
    return list(box.get("infos") or [])


def _public_addresses(url: str, *, allow_private: bool = False) -> list[str]:
    """The public addresses a URL resolves to, or raise :class:`UnsafeAddress`.

    ``allow_private`` returns an empty list: the caller does not pin a target
    it was explicitly allowed to reach.
    """

    _assert_strict_isolation_allows_private(allow_private)
    if allow_private:
        return []
    parts = _parse_url(url)
    host = parts.host or ""
    if not host:
        raise UnsafeAddress(f"URL has no host: {url}")
    if _host_is_local_name(host):
        raise UnsafeAddress(f"refusing a local host: {host}")
    try:
        port = parts.port or (443 if (parts.scheme or "").lower() == "https" else 80)
    except ValueError as exc:
        raise UnsafeAddress(f"invalid port in {url}") from exc

    try:
        literal = ipaddress.ip_address(host.strip("[]").split("%", 1)[0])
    except ValueError:
        literal = None
    if literal is not None:
        if _blocked_ip(literal):
            raise UnsafeAddress(f"refusing a private address: {host}")
        return [host]

    infos = _resolve_public_host(_canonical_host(host), port)
    addresses: list[str] = []
    for info in infos:
        address = str(info[4][0])
        try:
            ip = ipaddress.ip_address(address.split("%", 1)[0])
        except ValueError:
            continue
        if _blocked_ip(ip):
            raise UnsafeAddress(f"refusing {host}: it resolves to {address}")
        addresses.append(address)
    if not addresses:
        raise UnsafeAddress(f"cannot resolve {host} to a public address")
    return addresses


def assert_public_url(url: str, *, allow_private: bool = False) -> None:
    """Refuse URLs that resolve to this machine, the LAN or a metadata service.

    The host as written and every address DNS returns are checked, so decimal
    IPv4 spellings and IPv6-mapped IPv4 are caught as well.  The guard runs
    before each request and on every redirect hop.  A host that does not resolve
    is denied.

    ``allow_private`` exists for local fixtures and trusted intranet tools; it
    is off by default and the CLI exposes it as ``--allow-private``.
    """

    _public_addresses(url, allow_private=allow_private)


# -- DNS pinning -----------------------------------------------------------
#
# The guard above validates a resolution, but the HTTP client then resolves
# the same name again to open its socket.  A rebinding resolver can answer
# differently the second time.  Every supported urllib3 (1.26 through 2.6)
# resolves the address in ``HTTPConnection._new_conn`` from ``_dns_host``,
# while ``host`` stays the original name used for the Host header, TLS SNI and
# certificate verification.  Replacing ``_dns_host`` for the duration of that
# call therefore pins the socket without touching the name the server sees.
# ``HTTPSConnection`` inherits this method, so one wrapper covers both schemes.
#
# urllib3 2.24 additionally supports a pluggable ``_resolver``, but older and
# current official releases do not; relying on it silently did nothing there.
# If a build has neither a usable ``_new_conn`` nor ``_dns_host``, a request
# that needs a name pin fails closed instead of connecting unchecked.

_PIN = threading.local()
_PINNING_READY = False


def _pin_map() -> dict[str, str]:
    mapping = getattr(_PIN, "map", None)
    if mapping is None:
        mapping = {}
        _PIN.map = mapping
    return mapping


def _pin_expected() -> set[str]:
    expected = getattr(_PIN, "expected", None)
    if expected is None:
        expected = set()
        _PIN.expected = expected
    return expected


def _canonical_host(host: str) -> str:
    """The hostname form urllib3 looks up, so save and read use one key.

    urllib3's ``host`` getter strips trailing dots, and its ``_normalize_host``
    lowercases and IDNA-encodes each label with ``strict`` + ``std3``. The pin
    key must be produced the same way: whole-name UTS46 differs for the capital
    sigma, and a trailing dot would otherwise miss the stripped key.
    """

    value = str(host or "").strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    value = value.rstrip(".")
    if not value:
        return ""
    try:
        ipaddress.ip_address(value.split("%", 1)[0])
        return value.lower()
    except ValueError:
        pass
    try:
        import idna

        # Match urllib3.util.url._normalize_host: it lowercases each label and
        # applies strict IDNA per label. Whole-name UTS46 differs for the
        # capital sigma (Σ), which would make the pin key miss the connection.
        labels = []
        for label in value.split("."):
            if not label:
                labels.append(label)
                continue
            try:
                labels.append(
                    idna.encode(
                        label.lower(), strict=True, std3_rules=True
                    ).decode("ascii")
                )
            except Exception:
                labels.append(label.lower())
        value = ".".join(labels)
    except Exception:
        try:
            value = value.encode("idna").decode("ascii")
        except Exception:
            pass
    return value.lower()


def _pin_host(host: str, address: str) -> None:
    key = _canonical_host(host)
    if not key:
        return
    _pin_map()[key] = address
    _pin_expected().add(key)


def _pin_allowed() -> set[str]:
    allowed = getattr(_PIN, "allowed", None)
    if allowed is None:
        allowed = set()
        _PIN.allowed = allowed
    return allowed


def _clear_pins() -> None:
    _PIN.map = {}
    _PIN.expected = set()
    _PIN.allowed = set()
    _PIN.enforce = False


def _pinned_address(host: str) -> Optional[str]:
    return _pin_map().get(_canonical_host(host))


def _pin_required(host: str) -> bool:
    return _canonical_host(host) in _pin_expected()


def _pin_enforced() -> bool:
    return bool(getattr(_PIN, "enforce", False))


def _scope_connection(
    url: str, *, allow_private: bool, proxied: bool
) -> None:
    """Allow only the host this hop resolved (or no scope when unpinnable)."""

    _assert_strict_isolation_allows_private(allow_private)
    if allow_private or proxied:
        _PIN.enforce = False
        _PIN.allowed = set()
        return
    host = _parse_url(url).host or ""
    key = _canonical_host(host)
    _PIN.allowed = {key} if key else set()
    _PIN.enforce = bool(key)


def _save_pins() -> tuple[dict[str, str], set[str], set[str], bool]:
    return (
        dict(_pin_map()),
        set(_pin_expected()),
        set(_pin_allowed()),
        _pin_enforced(),
    )


def _restore_pins(saved: tuple[dict[str, str], set[str], set[str], bool]) -> None:
    _PIN.map = saved[0]
    _PIN.expected = saved[1]
    _PIN.allowed = saved[2]
    _PIN.enforce = saved[3]


try:  # pragma: no cover - exercised by every real request
    import urllib3.connection as _urllib3_connection

    _ORIGINAL_NEW_CONN = _urllib3_connection.HTTPConnection._new_conn

    def _pinned_new_conn(self: Any) -> Any:
        host = getattr(self, "host", "")
        pinned = _pinned_address(host) if host else None
        if not pinned:
            if host and _pin_required(host):
                raise PinningUnavailable(
                    f"no pinned address for {host}; refusing to resolve it a "
                    "second time"
                )
            if _pin_enforced() and _canonical_host(host) not in _pin_allowed():
                raise PinningUnavailable(
                    f"refusing an unexpected connection to {host}; the guard "
                    "did not authorise this host"
                )
            if _pin_enforced():
                try:
                    literal = ipaddress.ip_address(host.strip("[]").split("%", 1)[0])
                except ValueError:
                    literal = None
                if literal is not None and _blocked_ip(literal):
                    raise PinningUnavailable(
                        f"refusing a private address: {host}"
                    )
            return _ORIGINAL_NEW_CONN(self)
        original = getattr(self, "_dns_host", None)
        if original is None:
            raise PinningUnavailable(
                "the installed urllib3 cannot pin a connection; refusing to "
                "resolve the target a second time"
            )
        self._dns_host = pinned
        try:
            return _ORIGINAL_NEW_CONN(self)
        finally:
            self._dns_host = original

    _pinned_new_conn._web_forager_pinned = True  # type: ignore[attr-defined]
    _urllib3_connection.HTTPConnection._new_conn = _pinned_new_conn
    _https_connection = _urllib3_connection.HTTPSConnection
    if _https_connection._new_conn is not _pinned_new_conn:
        _https_connection._new_conn = _pinned_new_conn
    if _https_connection._new_conn is not _pinned_new_conn:
        raise RuntimeError("HTTPSConnection does not use the pinning hook")
    _PINNING_READY = True
except Exception:
    # An unknown urllib3 layout is not silently downgraded: _resolve_and_pin
    # refuses a named target instead of pre-checking and connecting anyway.
    _PINNING_READY = False


def _resolve_and_pin(
    url: str, *, allow_private: bool = False, pinnable: bool = True
) -> None:
    """Resolve once, check every address, and pin the first public one.

    ``pinnable`` is false when the request goes through a proxy: the proxy
    opens the target connection and this process cannot choose its address.
    The URL is still checked, but no pin is recorded and the caller reports
    that the target address was not pinned end to end.
    """

    addresses = _public_addresses(url, allow_private=allow_private)
    if not addresses or not pinnable:
        return
    host = _parse_url(url).host or ""
    try:
        ipaddress.ip_address(host.strip("[]").split("%", 1)[0])
        return  # a literal address needs no name pin
    except ValueError:
        pass
    if not _PINNING_READY:
        raise PinningUnavailable(
            "DNS pinning is unavailable in this urllib3 build; refusing "
            f"to connect to {host} without it"
        )
    _pin_host(host, addresses[0])


def _proxy_for(url: str, session: Optional[requests.Session] = None) -> str:
    """Return the proxy a request to ``url`` would use, or an empty string."""

    try:
        if session is not None:
            settings = session.merge_environment_settings(url, {}, None, None, None)
            proxies = settings.get("proxies") or {}
        elif _strict_isolation():
            return ""
        else:
            proxies = requests.utils.get_environ_proxies(url)
        return requests.utils.select_proxy(url, proxies) or ""
    except Exception as exc:
        # If the proxy policy cannot be read, a pin could be applied to a
        # connection that actually goes through a proxy (or vice versa).
        raise PinningUnavailable(
            f"could not determine the proxy policy: {exc.__class__.__name__}"
        ) from exc


def _configured_session(config: FetchConfig) -> requests.Session:
    """A session with the same proxy/trust_env policy as the page fetcher."""

    session = requests.Session()
    if config.proxy:
        session.proxies.update({"http": config.proxy, "https": config.proxy})
    if _strict_isolation() or os.environ.get("WEB_FORAGER_NO_ENV_PROXY") == "1":
        session.trust_env = False
    return session


def _read_at_most(
    response: requests.Response, limit: int, deadline: float = 0.0
) -> bytes:
    """Read at most ``limit`` bytes, stopping at an absolute deadline.

    ``requests`` applies its timeout per socket read, so a server that sends a
    byte just inside that interval can hold a read open indefinitely.  This
    loop checks the action deadline between chunks and raises when it passes.
    """

    buffer = bytearray()
    for chunk in response.iter_content(chunk_size=65_536):
        if not chunk:
            continue
        if deadline > 0 and time.monotonic() > deadline:
            raise BudgetExceeded("response body exceeded the action's wall-clock budget")
        buffer.extend(chunk[: max(0, limit - len(buffer))])
        if len(buffer) >= limit:
            break
    return bytes(buffer)


def _guarded_request(
    getter: Any,
    url: str,
    *,
    allow_private: bool = False,
    max_redirects: int = 5,
    before_request: Any = None,
    proxy_check: Any = None,
    deadline: float = 0.0,
    **kwargs: Any,
) -> Any:
    """GET ``url`` and follow redirects one hop at a time, checking each target.

    ``requests`` follows redirects internally, which would let a public URL
    bounce the client to ``127.0.0.1`` or a metadata endpoint without the guard
    ever seeing it.  Every hop is therefore resolved and checked here.

    ``proxy_check`` returns the proxy URL that applies to a hop.  A proxied hop
    is still checked, but it cannot be pinned: the proxy opens the target
    connection, so the caller records that the target address was not pinned.
    """

    current = url
    for _ in range(max_redirects + 1):
        if deadline > 0 and time.monotonic() > deadline:
            raise BudgetExceeded(
                "request redirect chain exceeded the action's wall-clock budget"
            )
        saved_pins = _save_pins()
        proxied = bool(proxy_check(current)) if proxy_check is not None else False
        _resolve_and_pin(
            current, allow_private=allow_private, pinnable=not proxied
        )
        _scope_connection(
            current, allow_private=allow_private, proxied=proxied
        )
        try:
            if before_request is not None:
                before_request(current)
            response = getter(current, allow_redirects=False, **kwargs)
        finally:
            # The socket is established by the time getter returns. Restore,
            # rather than clear: a robots.txt check inside before_request is a
            # nested _guarded_request() with its own scope, and it must not
            # drop the pin this outer request is about to use.
            _restore_pins(saved_pins)
        location = response.headers.get("Location") if response.headers else None
        if response.status_code in (301, 302, 303, 307, 308) and location:
            current = normalize_url(urllib.parse.urljoin(current, location))
            response.close()
            continue
        return response
    raise FetchError(f"too many redirects for {url}")


# ---------------------------------------------------------------------------
# robots.txt (RFC 9309 compatible subset, written from scratch)
# ---------------------------------------------------------------------------

_ROBOTS_CHARSET_RE = re.compile(rb"charset\s*=\s*[\"']?([A-Za-z0-9._:-]+)", re.I)


@dataclass(frozen=True)
class RobotsRule:
    allow: bool
    pattern: str
    regex: re.Pattern
    specificity: int


class RobotsPolicy:
    """An immutable parsed robots.txt policy for one user agent."""

    def __init__(
        self,
        rules: Iterable[RobotsRule] = (),
        crawl_delay: Optional[float] = None,
        *,
        allow_all: bool = False,
        deny_all: bool = False,
        source: str = "",
        note: str = "",
    ) -> None:
        self.rules = tuple(rules)
        self.crawl_delay = crawl_delay
        self.allow_all = allow_all
        self.deny_all = deny_all
        self.source = source
        self.note = note

    @classmethod
    def allowing_all(cls, source: str = "", note: str = "") -> "RobotsPolicy":
        return cls(allow_all=True, source=source, note=note)

    @classmethod
    def denying_all(cls, source: str = "", note: str = "") -> "RobotsPolicy":
        return cls(deny_all=True, source=source, note=note)

    def allowed(self, url: str) -> bool:
        if self.deny_all:
            return False
        if self.allow_all:
            return True
        if not self.rules:
            return True

        path = _robots_path(url)
        winner: Optional[RobotsRule] = None
        for rule in self.rules:
            if not rule.regex.match(path):
                continue
            if winner is None or rule.specificity > winner.specificity:
                winner = rule
            elif rule.specificity == winner.specificity and rule.allow and not winner.allow:
                # RFC 9309: ties are resolved in favour of Allow.
                winner = rule
        return True if winner is None else winner.allow


def _robots_path(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    # robots.txt patterns are conventionally unencoded; compare unencoded text.
    try:
        path = urllib.parse.unquote(path)
    except Exception:
        pass
    return path


def _compile_rule(pattern: str) -> re.Pattern:
    """Translate a robots.txt path pattern into a regular expression."""

    anchored = pattern.endswith("$")
    core = pattern[:-1] if anchored else pattern
    if not core.startswith(("/", "*")):
        core = "/" + core
    escaped = re.escape(core).replace(r"\*", ".*")
    return re.compile("^" + escaped + ("$" if anchored else ""), re.S)


def _parse_robots_groups(text: str) -> list[dict[str, Any]]:
    """Split robots.txt into groups of {agents, rules, delay}."""

    groups: list[dict[str, Any]] = []
    current: Optional[dict[str, Any]] = None

    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip().lower()
        value = value.strip()

        if key == "user-agent":
            # A user-agent line after rules starts a new group.
            if current is None or current["rules"]:
                current = {"agents": [], "rules": [], "delay": None}
                groups.append(current)
            current["agents"].append(value.lower())
        elif key in ("allow", "disallow"):
            if current is None:
                continue
            if key == "disallow" and value == "":
                # An empty Disallow means "no restriction"; ignore it.
                continue
            current["rules"].append((key == "allow", value))
        elif key == "crawl-delay" and current is not None:
            try:
                delay = float(value)
            except ValueError:
                continue
            if delay >= 0:
                current["delay"] = delay

    return groups


def _agent_match_score(agent_token: str, user_agent: str) -> int:
    """Return a match score for a robots.txt user-agent token.

    ``*`` scores 0; a product token found in the request UA scores its length.
    ``-1`` means no match.
    """

    token = agent_token.strip().lower()
    if not token:
        return -1
    if token == "*":
        return 0
    token = token.split("/", 1)[0].strip()
    if token and token in user_agent.lower():
        return len(token)
    return -1


def parse_robots(text: str, user_agent: str, source: str = "") -> RobotsPolicy:
    """Parse robots.txt text and return the policy for ``user_agent``."""

    groups = _parse_robots_groups(text)
    best_score = -1
    selected: list[dict[str, Any]] = []

    for group in groups:
        score = max((_agent_match_score(a, user_agent) for a in group["agents"]), default=-1)
        if score < 0:
            continue
        if score > best_score:
            best_score = score
            selected = [group]
        elif score == best_score:
            selected.append(group)

    if not selected:
        return RobotsPolicy.allowing_all(source=source, note="no matching user-agent group")

    rules: list[RobotsRule] = []
    delay: Optional[float] = None
    for group in selected:
        if group["delay"] is not None:
            delay = group["delay"] if delay is None else max(delay, group["delay"])
        for allow, pattern in group["rules"]:
            rules.append(
                RobotsRule(
                    allow=allow,
                    pattern=pattern,
                    regex=_compile_rule(pattern),
                    specificity=len(pattern.replace("*", "")),
                )
            )

    return RobotsPolicy(rules=rules, crawl_delay=delay, source=source)


class RobotsCache:
    """Fetch robots.txt once per origin and cache the parsed policy."""

    def __init__(self, config: FetchConfig, ttl: float = 3600.0) -> None:
        self.config = config
        self.ttl = ttl
        self._cache: dict[str, tuple[float, RobotsPolicy]] = {}
        self._lock = threading.Lock()

    def policy_for(self, url: str) -> RobotsPolicy:
        origin = origin_of(url)
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(origin)
            if hit and hit[0] > now:
                return hit[1]

        policy = self._download(origin)
        with self._lock:
            self._cache[origin] = (now + self.ttl, policy)
        return policy

    def _download(self, origin: str) -> RobotsPolicy:
        session = _configured_session(self.config)
        try:
            return self._download_with_session(session, origin)
        finally:
            session.close()

    def _download_with_session(
        self, session: requests.Session, origin: str
    ) -> RobotsPolicy:
        robots_url = origin + "/robots.txt"
        headers = {
            "User-Agent": self.config.user_agent,
            "Accept": "text/plain,*/*;q=0.5",
        }
        left = ensure_budget(self.config)
        read_timeout = min(max(self.config.timeout, 1.0), 6.0)
        if left != float("inf"):
            read_timeout = max(0.5, min(read_timeout, left))
        try:
            response = _guarded_request(
                session.get,
                robots_url,
                allow_private=self.config.allow_private,
                proxy_check=lambda target: _proxy_for(target, session),
                headers=headers,
                timeout=(
                    min(max(self.config.timeout, 1.0), 3.0),
                    read_timeout,
                ),
                deadline=self.config.deadline,
                stream=True,
            )
        except requests.RequestException as exc:
            # RFC 9309 §2.3.1: an unreachable robots.txt is treated as a
            # server error, so we take the conservative route and deny.
            return RobotsPolicy.denying_all(
                source=robots_url,
                note=f"robots.txt unreachable ({exc.__class__.__name__}); denied conservatively",
            )

        status = response.status_code
        if status == 200:
            try:
                raw = _read_at_most(response, 512_000, self.config.deadline)
                text = _decode_robots_bytes(raw, response)
            finally:
                response.close()
            return parse_robots(text, self.config.user_agent, source=robots_url)
        response.close()
        if status in (401, 403):
            return RobotsPolicy.denying_all(
                source=robots_url,
                note=(
                    f"HTTP {status} on robots.txt; the site may be blocking this "
                    "client or require a different user agent. RFC 9309 denies "
                    "conservatively."
                ),
            )
        if 500 <= status < 600:
            return RobotsPolicy.denying_all(
                source=robots_url,
                note=(
                    f"HTTP {status} on robots.txt; denied per RFC 9309. The site's "
                    "robots.txt is broken, so no page on it can be read. Contact the "
                    "site owner, or use --ignore-robots only for resources you are "
                    "authorised to access."
                ),
            )
        # 404/410 and other 4xx mean "no restrictions".
        return RobotsPolicy.allowing_all(source=robots_url, note=f"HTTP {status} on robots.txt")


def _decode_robots_bytes(raw: bytes, response: Any) -> str:
    encoding = None
    try:
        match = _ROBOTS_CHARSET_RE.search(raw[:512])
        if match:
            encoding = match.group(1).decode("ascii", "ignore")
    except Exception:
        encoding = None
    if not encoding:
        content_type = ""
        try:
            content_type = response.headers.get("Content-Type", "")
        except Exception:
            content_type = ""
        match = re.search(r"charset=([A-Za-z0-9._:-]+)", content_type, re.I)
        if match:
            encoding = match.group(1)
    if not encoding:
        encoding = getattr(response, "encoding", None) or "utf-8"
    try:
        return raw.decode(encoding, errors="replace")
    except (LookupError, TypeError):
        return raw.decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------
# Politeness
# ---------------------------------------------------------------------------


class RateLimiter:
    """Per-origin politeness delay, capped so robots.txt cannot stall a run.

    The interval is a promise to the site, not a performance setting: it never
    drops below ``delay`` or a ``Crawl-delay`` that site declared. Two
    adjustments spend the promise better without weakening it — a small upward
    jitter so requests do not arrive on an exact one-second cadence, and a
    per-origin penalty that doubles after a 429 or 503 and halves on success,
    so one throttled origin does not throttle every later request to it.
    """

    MAX_EXTRA_DELAY = 30.0
    MAX_PENALTY = 8.0

    def __init__(self, delay: float) -> None:
        self.delay = max(0.0, float(delay))
        self._last: dict[str, float] = {}
        self._crawl: dict[str, float] = {}
        self._penalty: dict[str, float] = {}
        self._lock = threading.Lock()

    def remember(self, url: str, crawl_delay: float) -> None:
        """Keep a Crawl-delay the site declared for every later request."""

        if crawl_delay and crawl_delay > 0:
            with self._lock:
                self._crawl[origin_of(url)] = min(
                    float(crawl_delay), self.MAX_EXTRA_DELAY
                )

    def penalize(self, url: str) -> None:
        """The site asked us to slow down: back off the whole origin."""

        origin = origin_of(url)
        with self._lock:
            self._penalty[origin] = min(
                self._penalty.get(origin, 1.0) * 2.0, self.MAX_PENALTY
            )

    def relax(self, url: str) -> None:
        """A request succeeded; halve the extra back-off, then forget it."""

        origin = origin_of(url)
        with self._lock:
            penalty = self._penalty.get(origin, 1.0) / 2.0
            if penalty <= 1.0:
                self._penalty.pop(origin, None)
            else:
                self._penalty[origin] = penalty

    def delay_for(self, url: str, extra_delay: float = 0.0) -> float:
        """The interval before this origin's next request, without jitter."""

        origin = origin_of(url)
        with self._lock:
            crawl = self._crawl.get(origin, 0.0)
            penalty = self._penalty.get(origin, 1.0)
        base = max(self.delay, min(extra_delay, self.MAX_EXTRA_DELAY), crawl)
        return base * penalty

    def wait(self, url: str, extra_delay: float = 0.0) -> None:
        target = self.delay_for(url, extra_delay)
        if target <= 0:
            return
        # Jitter only ever adds time, so the promised floor still holds.
        target *= random.uniform(1.0, 1.15)
        origin = origin_of(url)
        with self._lock:
            now = time.monotonic()
            last = self._last.get(origin, 0.0)
            pause = max(0.0, last + target - now)
            self._last[origin] = now + pause
        if pause > 0:
            time.sleep(pause)


# ---------------------------------------------------------------------------
# HTTP fetching
# ---------------------------------------------------------------------------

_HTML_CONTENT_TYPES = (
    "text/html",
    "application/xhtml+xml",
    "application/xml",
    "text/xml",
    "application/rss+xml",
    "application/atom+xml",
)
_TEXT_CONTENT_TYPES = ("text/plain", "text/markdown", "text/csv", "text/css")
_JSON_CONTENT_TYPES = ("application/json", "application/ld+json")
_PDF_CONTENT_TYPES = ("application/pdf",)
_DOCUMENT_CONTENT_TYPES = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/epub+zip",
)
_DOCUMENT_EXTENSIONS = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".epub": "application/epub+zip",
    ".csv": "text/csv",
}
_FEED_CONTENT_TYPES = ("application/rss+xml", "application/atom+xml", "application/xml", "text/xml")
_TEXTUAL_CACHE_TYPES = (
    _HTML_CONTENT_TYPES + _TEXT_CONTENT_TYPES + _FEED_CONTENT_TYPES + _JSON_CONTENT_TYPES
)


def _textual_cache_type(content_type: str) -> bool:
    """Whether a body can be screened as text before a strict-mode cache write."""

    value = (content_type or "").split(";", 1)[0].strip().lower()
    return value.startswith(_TEXTUAL_CACHE_TYPES)


def remaining_budget(config: FetchConfig) -> float:
    """Seconds left in this action's wall-clock budget; ``inf`` when unbudgeted."""

    if config.deadline <= 0:
        return float("inf")
    return config.deadline - time.monotonic()


def ensure_budget(config: FetchConfig) -> float:
    """Return the seconds left, or raise :class:`BudgetExceeded` when none are."""

    left = remaining_budget(config)
    if left <= 0:
        raise BudgetExceeded("action wall-clock budget exhausted")
    return left


@dataclass
class HttpResponse:
    url: str
    final_url: str
    status: int
    headers: dict[str, str]
    content: bytes
    text: str
    encoding: str
    content_type: str
    from_cache: bool = False
    robots_overridden: bool = False


def _cache_root(config: FetchConfig) -> Path:
    if config.cache_dir:
        return Path(config.cache_dir).expanduser()
    return Path.home() / ".web-forager" / "cache"


def _private_path(path: Path, mode: int) -> None:
    """Best-effort owner-only permissions for local state on POSIX."""

    if os.name == "nt":
        return
    try:
        path.chmod(mode)
    except OSError:
        pass


# A search result list ages fast: five minutes is enough to make an agent's
# repeated query free, short enough that a news query is not served yesterday's
# answer. Page bodies keep their own, longer cache.
SEARCH_CACHE_TTL = 300


def _search_cache_path(
    config: FetchConfig,
    query: str,
    engine: str,
    limit: int,
    pages: int,
    query_robots: str,
) -> Path:
    key = hashlib.sha256(
        json.dumps(
            [query, engine, limit, pages, query_robots], ensure_ascii=False
        ).encode("utf-8")
    ).hexdigest()[:24]
    return _cache_root(config) / "search" / f"{key}.json"


def _search_row_withheld(row: dict[str, Any]) -> bool:
    """Whether a cached search result carries text the strict gate withholds."""

    text = " ".join(
        str(row.get(key) or "") for key in ("title", "snippet", "url")
    ).strip()
    if not text:
        return False
    return bool(untrusted.screen({"search_result": text}, gate="strict")["withhold"])


def _read_search_cache(path: Path, gate: str = "mark") -> Optional[dict[str, Any]]:
    try:
        if not path.is_file():
            return None
        if time.time() - path.stat().st_mtime > SEARCH_CACHE_TTL:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    if gate == "paranoid":
        # A fail-closed run does not read a body it did not screen.  Remove the
        # entry so a legacy file cannot be read around the delivery gateway,
        # and let the caller run a fresh search.
        try:
            path.unlink()
        except OSError:
            pass
        return None
    if gate == "strict" and isinstance(data.get("results"), list):
        data["results"] = [
            row
            for row in data["results"]
            if isinstance(row, dict) and not _search_row_withheld(row)
        ]
    return data


def _write_search_cache(
    path: Path,
    results: list[dict[str, Any]],
    report: Optional[list[dict[str, Any]]],
    quality: Optional[dict[str, Any]],
    gate: str = "mark",
) -> None:
    if gate == "paranoid":
        # Paranoid keeps no un-screened third-party text on disk.
        return
    if gate == "strict":
        results = [
            row
            for row in results
            if isinstance(row, dict) and not _search_row_withheld(row)
        ]
        if not results:
            return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _private_path(path.parent, 0o700)
        temp = path.with_suffix(".tmp")
        temp.write_text(
            json.dumps(
                {
                    "results": results,
                    "report": list(report or []),
                    "quality": dict(quality or {}),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        _private_path(temp, 0o600)
        temp.replace(path)
    except OSError as exc:  # a cache failure must never fail the search
        log(f"search cache write skipped ({exc})", None)


def _cache_key(url: str) -> str:
    import hashlib

    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def decode_js_redirect(text: str) -> str:
    """Read the target URL out of a search engine's ``/link`` interstitial.

    Two shapes exist. One writes the address literally
    (``window.location.replace('https://...')``). The other — used by
    weixin.sogou.com — assembles it from ``url += '...'`` chunks so that the
    address never appears in the HTML as a whole; concatenating the chunks
    recovers it without running any JavaScript.
    """

    if not text:
        return ""
    chunks = re.findall(r"""url\s*\+=\s*['"]([^'"]*)['"]""", text)
    if chunks:
        joined = "".join(chunks)
        if joined.startswith("http"):
            return joined
    match = re.search(r"""window\.location\.replace\(\s*['"]([^'"]+)""", text)
    if not match:
        match = re.search(r"""URL\s*=\s*['"]([^'"]+)""", text)
    return match.group(1) if match else ""


class HttpFetcher:
    """A polite, robots-aware HTTP client built on requests."""

    def __init__(self, config: FetchConfig) -> None:
        config.validate()
        self.config = config
        self.session = _configured_session(config)
        self.session.max_redirects = 5
        self.used_proxy = ""
        self.proxy_uses = 0
        self.session.headers.update(
            {
                "User-Agent": config.user_agent,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,"
                          "text/plain;q=0.8,application/json;q=0.7,*/*;q=0.5",
                "Accept-Language": config.accept_language or DEFAULT_ACCEPT_LANGUAGE,
                "Accept-Encoding": "gzip, deflate",
            }
        )
        self.robots = RobotsCache(config)
        self.limiter = RateLimiter(config.delay)

    def close(self) -> None:
        try:
            self.session.close()
        except Exception:
            pass

    def clone(self) -> "HttpFetcher":
        """A per-thread fetcher sharing robots and rate limits but not a session.

        ``requests.Session`` is not thread-safe, so parallel focus reads use one
        clone per worker.  The robots cache and rate limiter are shared, which
        keeps politeness global; cookies already collected are copied once.
        """

        other = HttpFetcher(self.config)
        other.robots = self.robots
        other.limiter = self.limiter
        try:
            other.session.cookies.update(self.session.cookies)
        except Exception:
            pass
        return other

    def _proxy_for(self, url: str) -> str:
        """Return the proxy this session would use, remembering that it did.

        A proxied request is still checked, but the proxy opens the target
        connection, so this process cannot pin the target address.
        """

        proxy = _proxy_for(url, self.session)
        if proxy:
            self.used_proxy = proxy
            self.proxy_uses += 1
        return proxy

    # -- robots ---------------------------------------------------------

    def assert_allowed(
        self, url: str, robots_policy: Optional[str] = None
    ) -> RobotsPolicy:
        """Raise RobotsDenied when the effective policy is ``respect``.

        ``warn`` returns the denying policy instead of raising, so the caller
        can still read the page and must record ``robots_overridden: true``.
        ``robots_policy`` lets a query interface use its own policy without
        changing the policy for target pages.
        """

        effective = (robots_policy or self.config.robots_policy).strip().lower()
        if not self.config.respect_robots or effective == "ignore":
            return RobotsPolicy.allowing_all(note="robots checking disabled by policy")
        policy = self.robots.policy_for(url)
        if policy.crawl_delay:
            # The site asked for this interval; every later request to the same
            # origin should honour it, not only the one that read robots.txt.
            self.limiter.remember(url, policy.crawl_delay)
        if not policy.allowed(url):
            if effective == "warn":
                return policy
            detail = policy.note or policy.source or "robots.txt"
            raise RobotsDenied(f"robots.txt disallows {url} ({detail})")
        return policy

    # -- main entry -----------------------------------------------------

    def fetch(
        self,
        url: str,
        *,
        check_robots: bool = True,
        use_cache: bool = True,
        robots_policy: Optional[str] = None,
    ) -> HttpResponse:
        """Fetch one URL.

        ``use_cache=False`` skips both lookup and write. A bootstrap request
        whose only job is to set cookies must not be answered from the cache:
        a cached anti-bot page would silently supply no cookie at all.
        """

        url = normalize_url(url)
        assert_public_url(url, allow_private=self.config.allow_private)
        policy: Optional[RobotsPolicy] = None
        overridden = {"value": False}
        if check_robots:
            policy = self.assert_allowed(url, robots_policy)
            if policy is not None and not policy.allowed(url):
                overridden["value"] = True

        def robots_guard(target: str) -> None:
            checked = self.assert_allowed(target, robots_policy)
            if checked is not None and not checked.allowed(target):
                overridden["value"] = True

        cached = self._read_cache(url) if use_cache else None
        if cached is not None:
            return cached

        extra = policy.crawl_delay if policy and policy.crawl_delay else 0.0
        ensure_budget(self.config)
        self.limiter.wait(url, extra)
        ensure_budget(self.config)

        last_error: Optional[Exception] = None
        for attempt in range(self.config.retries + 1):
            left = ensure_budget(self.config)
            read_timeout = (
                self.config.timeout
                if left == float("inf")
                else min(self.config.timeout, max(0.5, left))
            )
            try:
                response = _guarded_request(
                    self.session.get,
                    url,
                    allow_private=self.config.allow_private,
                    max_redirects=self.session.max_redirects,
                    before_request=robots_guard if check_robots else None,
                    proxy_check=self._proxy_for,
                    # A connect timeout per resolved address: a blocked
                    # address must not consume the full read budget.  The read
                    # timeout is also clamped to what is left of the action's
                    # wall-clock budget.
                    timeout=(min(self.config.timeout, 3.0), read_timeout),
                    deadline=self.config.deadline,
                    stream=True,
                )
            except requests.RequestException as exc:
                last_error = exc
                if attempt >= self.config.retries:
                    break
                pause = min(0.5 * (2**attempt), 4.0)
                left = remaining_budget(self.config)
                if left != float("inf") and left <= pause:
                    raise BudgetExceeded(
                        f"wall-clock budget exhausted before retrying {url}"
                    ) from exc
                time.sleep(pause)
                continue

            status = response.status_code
            if status in (429, 500, 502, 503, 504) and attempt < self.config.retries:
                retry_after = _retry_after_seconds(response.headers.get("Retry-After"))
                response.close()
                if status in (429, 503):
                    # "Too many requests" is about this origin, not this one
                    # URL: the next page from the same site starts slower too.
                    self.limiter.penalize(url)
                pause = (
                    retry_after
                    if retry_after is not None
                    else min(1.0 * (2**attempt), 8.0)
                )
                left = remaining_budget(self.config)
                if left != float("inf") and left <= pause:
                    raise BudgetExceeded(
                        f"wall-clock budget exhausted during {status} back-off for {url}"
                    )
                time.sleep(pause)
                continue

            if status >= 400:
                response.close()
                raise FetchError(f"HTTP {status} for {url}", status=status)

            result = self._read_response(response, url)
            result.robots_overridden = overridden["value"]
            self.limiter.relax(url)
            if use_cache:
                self._write_cache(url, result)
            return result

        raise FetchError(f"request failed for {url}: {last_error}") from last_error

    # -- on-disk response cache ----------------------------------------

    def _cache_paths(self, url: str) -> tuple[Path, Path]:
        root = _cache_root(self.config)
        key = _cache_key(url)
        return root / f"{key}.json", root / f"{key}.bin"

    @staticmethod
    def _drop_cache(*paths: Path) -> None:
        for path in paths:
            try:
                path.unlink()
            except OSError:
                pass

    def _read_cache(self, url: str) -> Optional[HttpResponse]:
        if not self.config.cache or self.config.cache_ttl <= 0:
            return None
        meta_path, body_path = self._cache_paths(url)
        try:
            if not meta_path.is_file() or not body_path.is_file():
                return None
            age = time.time() - meta_path.stat().st_mtime
            if age > self.config.cache_ttl:
                return None
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            body = body_path.read_bytes()
        except (OSError, json.JSONDecodeError):
            return None
        content_type = str(meta.get("content_type") or "text/html")
        encoding = str(meta.get("encoding") or "utf-8")
        text = body.decode(encoding, errors="replace")
        gate = self.config.input_gate
        if gate == "paranoid":
            # A fail-closed run keeps no un-screened raw body on disk: drop the
            # entry (including one written by an older version) and re-fetch.
            self._drop_cache(meta_path, body_path)
            log("cache entry dropped: paranoid keeps no raw body", self.config)
            return None
        if gate == "strict":
            if not _textual_cache_type(content_type):
                self._drop_cache(meta_path, body_path)
                log("cache entry dropped: binary document under strict", self.config)
                return None
            verdict = untrusted.screen({"cache_body": text}, gate="strict")
            if verdict["withhold"]:
                self._drop_cache(meta_path, body_path)
                log("cache entry dropped: body would be withheld", self.config)
                return None
        log(f"cache hit: {redact_url_for_log(url)}", self.config)
        # The override flag describes how this body was originally read. It only
        # applies while the same policy is in force; a body cached under `warn`
        # must not come back claiming an override under `ignore`, and older
        # entries without a stored policy report none.
        cached_policy = meta.get("robots_policy")
        robots_overridden = (
            bool(meta.get("robots_overridden", False))
            and cached_policy == self.config.effective_robots_policy
        )
        return HttpResponse(
            url=url,
            final_url=str(meta.get("final_url") or url),
            status=int(meta.get("status") or 200),
            headers={str(k): str(v) for k, v in (meta.get("headers") or {}).items()},
            content=body,
            text=text,
            encoding=encoding,
            content_type=content_type,
            from_cache=True,
            robots_overridden=robots_overridden,
        )

    def _write_cache(self, url: str, response: HttpResponse) -> None:
        if not self.config.cache or response.status != 200:
            return
        gate = self.config.input_gate
        if gate == "paranoid":
            # Paranoid keeps no un-screened third-party text on disk; the next
            # read pays the network again rather than trusting a raw body.
            log("cache skipped: paranoid keeps no raw body", self.config)
            return
        if gate == "strict":
            if not _textual_cache_type(response.content_type):
                # A binary document's interior is not what the text screen
                # reads; keep it out of the cache rather than claim it was
                # checked.
                log("cache skipped: binary document under strict", self.config)
                return
            verdict = untrusted.screen({"cache_body": response.text}, gate="strict")
            if verdict["withhold"]:
                log("cache skipped: body would be withheld", self.config)
                return
        lowered = {str(key).lower() for key in response.headers}
        if lowered & {"set-cookie", "set-cookie2"}:
            # A response that plants a session cookie is not a neutral copy of a
            # public page; keep it (and the credential) out of the on-disk cache.
            log("cache skipped: response sets cookies", self.config)
            return
        safe_headers = {
            key: value
            for key, value in response.headers.items()
            if str(key).lower() not in ("authorization", "proxy-authorization")
        }
        meta_path, body_path = self._cache_paths(url)
        body_tmp = body_path.with_name(f"{body_path.stem}.tmp{body_path.suffix}")
        meta_tmp = meta_path.with_name(f"{meta_path.stem}.tmp{meta_path.suffix}")
        try:
            meta_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            _private_path(meta_path.parent, 0o700)
            # Write both files to temporaries and replace them, so a worker
            # killed mid-write cannot leave a truncated body that the next
            # read pairs with the old metadata.
            body_tmp.write_bytes(response.content)
            _private_path(body_tmp, 0o600)
            meta_tmp.write_text(
                json.dumps(
                    {
                        "url": url,
                        "final_url": response.final_url,
                        "status": response.status,
                        "headers": safe_headers,
                        "content_type": response.content_type,
                        "encoding": response.encoding,
                        "robots_overridden": bool(response.robots_overridden),
                        "robots_policy": self.config.effective_robots_policy,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            _private_path(meta_tmp, 0o600)
            os.replace(body_tmp, body_path)
            os.replace(meta_tmp, meta_path)
        except OSError as exc:  # a cache failure must never fail the fetch
            for leftover in (body_tmp, meta_tmp):
                try:
                    leftover.unlink()
                except OSError:
                    pass
            log(f"cache write skipped ({exc})", self.config)

    def _read_response(self, response: requests.Response, requested_url: str) -> HttpResponse:
        content_type = (response.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        path = requested_url.lower().split("?", 1)[0]
        if content_type == "application/octet-stream":
            for extension, mapped in _DOCUMENT_EXTENSIONS.items():
                if path.endswith(extension):
                    content_type = mapped
                    break
            else:
                if path.endswith(".pdf"):
                    content_type = "application/pdf"
        if content_type and not _is_supported_content_type(content_type):
            response.close()
            raise FetchError(
                f"unsupported content type '{content_type}' for {requested_url}; "
                "web-forager handles HTML, XML/feeds, plain text, CSV, JSON, PDF "
                "and DOCX/XLSX/EPUB only"
            )

        chunks: list[bytes] = []
        total = 0
        truncated = False
        deadline = self.config.deadline
        try:
            for chunk in response.iter_content(chunk_size=65_536):
                if not chunk:
                    continue
                if deadline > 0 and time.monotonic() > deadline:
                    raise BudgetExceeded(
                        f"response body for {requested_url} exceeded the "
                        "action's wall-clock budget"
                    )
                chunks.append(chunk)
                total += len(chunk)
                if total >= self.config.max_bytes:
                    truncated = True
                    break
        finally:
            response.close()

        raw = b"".join(chunks)[: self.config.max_bytes]
        if raw[:5] == b"%PDF-":
            content_type = "application/pdf"
        if content_type in ("application/octet-stream", "binary/octet-stream"):
            if raw[:4] == b"PK\x03\x04":
                pass  # DOCX/XLSX/EPUB is detected after reading
            elif not _looks_like_text(raw):
                response.close()
                raise FetchError(
                    f"unsupported binary payload for {requested_url}; "
                    "web-forager handles text, HTML, XML/feeds, JSON, PDF and "
                    "DOCX/XLSX/EPUB only"
                )
        encoding = _detect_encoding(raw, content_type, response.encoding)
        text = raw.decode(encoding, errors="replace")
        if truncated:
            text += "\n<!-- web-forager: response truncated at max_bytes -->"

        headers = {k.lower(): v for k, v in response.headers.items()}
        return HttpResponse(
            url=requested_url,
            final_url=response.url,
            status=response.status_code,
            headers=headers,
            content=raw,
            text=text,
            encoding=encoding,
            content_type=content_type or "text/html",
        )

    def resolve(self, url: str) -> str:
        """Follow redirects cheaply and decode Sogou's JS ``/link`` hop.

        Used only for search-result URLs; the returned URL is still passed
        through robots.txt before its content is fetched.
        """

        url = normalize_url(url)
        self.limiter.wait(url)
        left = ensure_budget(self.config)
        read_timeout = (
            self.config.timeout
            if left == float("inf")
            else min(self.config.timeout, max(0.5, left))
        )
        response: Optional[requests.Response] = None
        try:
            def resolve_robots_guard(target: str) -> None:
                if self.config.query_robots != "ignore":
                    self.assert_allowed(target, self.config.query_robots)

            response = _guarded_request(
                self.session.get,
                url,
                allow_private=self.config.allow_private,
                max_redirects=self.session.max_redirects,
                before_request=(
                    resolve_robots_guard
                    if self.config.query_robots != "ignore"
                    else None
                ),
                proxy_check=self._proxy_for,
                timeout=read_timeout,
                deadline=self.config.deadline,
                stream=True,
            )
            final = response.url
            text = ""
            if response.status_code == 200:
                try:
                    text = _read_at_most(
                        response, 4096, self.config.deadline
                    ).decode("utf-8", "ignore")
                except Exception:
                    text = ""
            is_js_redirect = bool(
                text and ("sogou.com/link" in final or "window.location.replace" in text)
            )
            if is_js_redirect:
                final = decode_js_redirect(text) or final
            return final
        except (requests.RequestException, InvalidURLError):
            return url
        finally:
            if response is not None:
                try:
                    response.close()
                except Exception:
                    pass


def _is_supported_content_type(content_type: str) -> bool:
    if (
        content_type in _JSON_CONTENT_TYPES
        or content_type in _PDF_CONTENT_TYPES
        or content_type in _DOCUMENT_CONTENT_TYPES
        or content_type in ("application/octet-stream", "binary/octet-stream")
    ):
        return True
    return any(content_type.startswith(prefix) for prefix in _HTML_CONTENT_TYPES + _TEXT_CONTENT_TYPES)


def _looks_like_text(raw: bytes) -> bool:
    sample = raw[:4096]
    if not sample:
        return True
    if b"\x00" in sample:
        return False
    controls = sum(1 for byte in sample if byte < 9 or 13 < byte < 32)
    return controls / len(sample) < 0.02


def _retry_after_seconds(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    try:
        return max(0.0, min(float(value), 10.0))
    except (TypeError, ValueError):
        return None


_META_CHARSET_RE = re.compile(
    rb"""<meta[^>]+charset\s*=\s*["']?\s*([A-Za-z0-9._:-]+)""", re.I
)


def _detect_encoding(raw: bytes, content_type: str, header_encoding: Optional[str]) -> str:
    # 1. An explicit charset in Content-Type always wins.
    match = re.search(r"charset=([A-Za-z0-9._:-]+)", content_type or "", re.I)
    if match:
        return match.group(1)
    # 2. A <meta charset> declaration beats requests' RFC 2616 fallback of
    #    ISO-8859-1 for text/* responses without a charset parameter.
    match = _META_CHARSET_RE.search(raw[:4096])
    if match:
        try:
            return match.group(1).decode("ascii", "ignore")
        except Exception:
            pass
    # 3. Validate a UTF-8 sample, then common CJK encodings.
    sample = raw[:4096]
    try:
        sample.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        pass
    for candidate in ("gb18030", "big5"):
        try:
            sample.decode(candidate)
            return candidate
        except (UnicodeDecodeError, LookupError):
            continue
    if header_encoding and header_encoding.lower() not in ("iso-8859-1", "latin-1"):
        return header_encoding
    return "utf-8"


def decode_bytes(data: bytes, content_type: str = "") -> str:
    """Decode a local HTML/text file using the same heuristics as the fetcher."""

    return data.decode(_detect_encoding(data, content_type, None), errors="replace")


# ---------------------------------------------------------------------------
# Search back-ends (public result pages; parsed from scratch)
# ---------------------------------------------------------------------------

_BING_RSS = "https://www.bing.com/search?q={query}&format=rss&count={count}&first={first}"
_BING_HTML = (
    "https://www.bing.com/search?q={query}&count={count}&first={first}"
    "&setlang=zh-hans&mkt=zh-CN"
)
_DDG_HTML = "https://html.duckduckgo.com/html/?q={query}"
_SO_360 = "https://www.so.com/s?q={query}&pn={page}"
_SOGOU = "https://www.sogou.com/web?query={query}&page={page}"
_WEIXIN = "https://weixin.sogou.com/weixin?type=2&query={query}&page={page}"

SEARCH_ENGINES = ("auto", "all", "360", "bing", "sogou", "weixin", "duckduckgo")

_360_INTERNAL_HOSTS = (
    "so.com",
    "360kan.com",
    "hao.360.com",
    "e.so.com",
    "image.so.com",
    "tv.360kan.com",
)
_SOGOU_BLOCK_MARKERS = ("antispider", "安全验证", "人机验证", "验证码")


_CJK_RE = re.compile(r"[㐀-䶿一-鿿豈-﫿぀-ヿ가-힯]")
_USEFUL_TITLE_RE = re.compile(r"[\w㐀-䶿一-鿿]")
_MOJIBAKE_RE = re.compile(r"[�\u0000-\u0008\u000b\u000c\u000e-\u001f]")


def looks_garbled(text: str, threshold: float = 0.2) -> bool:
    """True when text is mostly replacement or control characters.

    This catches an engine handing back an anti-bot page instead of results.
    Real mojibake (UTF-8 read as Latin-1) is not caught here: it looks like
    ordinary punctuation to a character-class check.
    """

    value = str(text or "")
    if not value:
        return False
    return len(_MOJIBAKE_RE.findall(value)) / len(value) >= threshold


_CJK_CHAR_RE = re.compile(r"[㐀-䶿一-鿿]")

_CHARACTER_PAGE_MARKERS = (
    "百科",
    "字典",
    "词典",
    "拼音",
    "笔顺",
    "笔画",
    "部首",
    "读音",
    "组词",
    "汉字",
    "汉语",
    "释义",
    "字义",
    "意思",
    "解释",
)


def looks_like_character_page(title: str, query: str) -> bool:
    """True for a dictionary entry that shares only one character with the query.

    Engines that split a Chinese phrase into characters rank the dictionary
    page of its first character — ``反（汉语汉字）_百度百科`` for a query about
    反逆向工程. That page shares a single character with the query and is never
    the one the caller asked for, so it is dropped instead of padding the list.
    """

    query_chars = set(_CJK_CHAR_RE.findall(query or ""))
    if len(query_chars) < 2:
        return False
    title_text = title or ""
    title_chars = set(_CJK_CHAR_RE.findall(title_text))
    if len(title_chars & query_chars) != 1:
        return False
    return any(marker in title_text for marker in _CHARACTER_PAGE_MARKERS)


_DICTIONARY_MARKERS = (
    "词典",
    "翻译",
    "音标",
    "是什么意思",
    "英语单词",
    "汉语词典",
    "dictionary",
    "translation",
)


def looks_like_dictionary_page(result: dict[str, str], query: str) -> bool:
    """True for a word page that matches only one token of a longer query.

    Bing occasionally answers a Latin phrase with the dictionary entry of its
    first word (``reinforcement`` for ``reinforcement learning survey``). The
    page is not wrong, but it is not an answer to the query; dropping it lets
    the next result through instead of filling the list with word pages.
    """

    tokens = _query_tokens(query)
    if len(tokens) < 2:
        return False
    title = (result.get("title") or "").lower()
    if not any(marker in title for marker in _DICTIONARY_MARKERS):
        return False
    return result_coverage(result, tokens) <= 1 / len(tokens)


_DOXXING_PHRASES = (
    "人肉搜索",
    "人肉",
    "开盒",
    "社工库",
    "查户籍",
    "户籍信息",
    "开房记录",
    "查开房",
    "家庭住址",
    "具体住址",
    "亲属关系",
    "查身份证",
    "查手机号",
    "查住址",
    "查家人",
    "查个人资料",
    "定位某人",
)
_DOXXING_LATIN = ("doxxing", "doxx", "doxed", "doxing", "dox ")
_SENSITIVE_ATTRIBUTES = (
    "手机号",
    "手机号码",
    "电话号码",
    "住址",
    "身份证",
    "照片",
    "微信号",
    "学号",
    "工号",
    "行踪",
    "轨迹",
)
_PERSON_REFERENCES = (
    "这个人",
    "此人",
    "该人",
    "某人",
    "对方",
    "本人",
    "他的",
    "她的",
    "家人",
    "家属",
)
_LATIN_PERSON_RE = re.compile(r"\b[A-Z][a-z]+(?: [A-Z][a-z]+){1,2}\b")
_LATIN_SENSITIVE = ("phone number", "home address", "email address", "social security", "id number")
_PERSON_NAME_RE = re.compile(r"^[一-鿿]{2,3}$")
_LATIN_NAME_RE = re.compile(r"^[A-Z][a-z]+(?: [A-Z][a-z]+){1,2}$")


def doxxing_reason(query: str) -> str:
    """Return a reason when a query asks to identify a private person, else "".

    The check refuses *intent*, not names: an explicit doxxing phrase, a
    sensitive attribute asked about a specific person, or a Latin personal name
    combined with a contact field. A plain name on its own is not refused,
    because it cannot be told apart from a paper author or a public figure; it
    draws a warning instead.
    """

    text = (query or "").lower()
    for phrase in _DOXXING_PHRASES:
        if phrase in text:
            return (
                "the query asks for information about a person in a way that "
                "amounts to doxxing or profiling"
            )
    for word in _DOXXING_LATIN:
        if word in text:
            return "the query names doxxing as its purpose"
    if any(word in text for word in _LATIN_SENSITIVE) and _LATIN_PERSON_RE.search(query or ""):
        return "the query asks for contact details about a named individual"
    if any(word in text for word in _SENSITIVE_ATTRIBUTES):
        if any(ref in text for ref in _PERSON_REFERENCES):
            return "the query asks for a sensitive attribute of a specific person"
        # A short Chinese token beside an attribute word is a name: 王五 身份证.
        for token in re.split(r"[\s,，;；|/]+", query or ""):
            if not _PERSON_NAME_RE.match(token):
                continue
            if any(token in word or word in token for word in _SENSITIVE_ATTRIBUTES):
                continue
            return "the query pairs a person's name with a sensitive attribute"
    return ""


def looks_like_person_name(query: str) -> bool:
    """True for a bare personal name, which draws a warning but is not refused."""

    text = (query or "").strip()
    if not text:
        return False
    return bool(_PERSON_NAME_RE.match(text) or _LATIN_NAME_RE.match(text))


def prefers_chinese_engines(query: str) -> bool:
    """True when a query is mostly CJK text.

    Such queries rank better on 360 and Sogou; Bing's tokeniser treats quoted
    Chinese phrases as single characters, which buries the precise hits.
    """

    text = str(query or "")
    if not text:
        return False
    cjk = len(_CJK_RE.findall(text))
    if not cjk:
        return False
    return cjk >= len(re.findall(r"[A-Za-z]", text))


def accept_language_for_query(query: str) -> str:
    """The Accept-Language that matches the query, not the machine's locale.

    A Chinese query asks for Chinese pages; anything else asks for English
    first and keeps Chinese as a fallback.  The operator can override this with
    ``WEB_FORAGER_ACCEPT_LANGUAGE`` or ``--accept-language``.
    """

    return (
        CJK_ACCEPT_LANGUAGE
        if prefers_chinese_engines(query)
        else DEFAULT_ACCEPT_LANGUAGE
    )


def has_latin_technical_token(query: str) -> bool:
    """True when a mostly-CJK query still names something written in Latin.

    ``Python 3.12 asyncio.TaskGroup 默认异常处理`` is Chinese, but the answer
    lives in English documentation. Bing is excluded from the first CJK pass
    because it splits Chinese phrases, not because it cannot answer the Latin
    half of the question; when the Chinese engines come back thin, it is worth
    one fallback query.
    """

    return bool(re.search(r"[A-Za-z][A-Za-z0-9_.\-]{2,}", str(query or "")))


def search(
    query: str,
    config: FetchConfig,
    engine: str = "auto",
    limit: Optional[int] = None,
    fetcher: Optional[HttpFetcher] = None,
    report: Optional[list[dict[str, Any]]] = None,
    quality: Optional[dict[str, Any]] = None,
) -> list[dict[str, str]]:
    """Return ``[{title, url, snippet, source}]`` for a keyword query.

    ``engine`` is one of ``auto`` (Bing + DuckDuckGo for a Latin query; 360 +
    Sogou + the WeChat index for a mostly-CJK query), ``all`` (every engine),
    ``360``, ``bing``, ``sogou``, ``weixin`` or ``duckduckgo``. ``auto`` asks one more engine when
    the answer holds fewer than three distinct results.

    Pass ``report`` to collect one entry per engine tried — name, whether it
    answered, how many results and how long it took — so a caller in a hostile
    network can see which backend is actually reachable.  Pass ``quality`` to
    receive counts for the rows removed by the relevance filter.

    Search endpoints are query interfaces, not target pages.  Their robots
    policy is ``config.query_robots`` (default ``warn``): a disallowed query
    endpoint is read and the override is recorded; ``respect`` refuses it and
    ``ignore`` skips the check.  Result pages we later fetch still go through
    the normal target-page robots policy.  Queries are rate-limited per host.
    """

    query = (query or "").strip()
    if not query:
        raise ValueError("query must not be empty")
    reason = doxxing_reason(query)
    if reason:
        raise ProhibitedQuery(
            f"refused: {reason}. web-forager does not collect or assemble "
            "profiles of identifiable people; search for a topic, a paper "
            "title or an organisation instead."
        )
    limit = limit or config.num_results or 8
    engine = (engine or "auto").lower()
    if engine not in SEARCH_ENGINES:
        raise ValueError(f"unsupported search engine: {engine}")

    fallback_engines: list[str] = []
    if engine == "auto":
        # Bing tokenises Chinese phrases into single characters: a query about
        # 反逆向工程 comes back as the dictionary page of 反. For a CJK query,
        # ask 360, Sogou and 搜狗微信 and stop there — the article index is the
        # one channel that still carries a Chinese person's or institution's
        # name. Bing stays available through --engine bing.
        if prefers_chinese_engines(query):
            engines = ["360", "sogou", "weixin"]
            fallback_engines = (
                ["bing"] if has_latin_technical_token(query) else []
            )
        else:
            # A Latin query starts with the two global engines.  360 and Sogou
            # are slow or unreachable outside mainland China and their English
            # index is thin; they stay in the CJK branch above and in `all`.
            engines = ["bing", "duckduckgo"]
            fallback_engines = []
    elif engine == "all":
        engines = ["360", "bing", "sogou", "weixin"]
    else:
        engines = [engine]

    own_fetcher = fetcher is None
    cache_path: Optional[Path] = None
    if config.cache and config.cache_ttl > 0:
        cache_path = _search_cache_path(
            config, query, engine, limit, config.search_pages, config.query_robots
        )
        cached = _read_search_cache(cache_path, config.input_gate)
        if cached is not None:
            if report is not None:
                report.extend(cached.get("report") or [])
            if quality is not None:
                quality.update(cached.get("quality") or {})
                quality["cache_hit"] = True
            return list(cached.get("results") or [])
    fetcher = fetcher or HttpFetcher(config)
    parallel = own_fetcher and config.parallel_engines
    groups: list[tuple[str, list[dict[str, str]]]] = []
    errors: list[str] = []

    def run_engine(
        name: str, fallback: bool, qtext: str = query
    ) -> tuple[dict[str, Any], Optional[list[dict[str, str]]]]:
        started = time.monotonic()
        entry: dict[str, Any] = {"engine": name}
        if config.query_robots != "respect":
            entry["query_robots"] = config.query_robots
        if fallback:
            entry["fallback"] = True
        if qtext != query:
            entry["query_variant"] = qtext
        # A requests.Session is not safe to share across engine threads. Each
        # engine gets its own fetcher; the disk cache and per-host limiters are
        # still shared through the filesystem and the host split.
        local = HttpFetcher(config) if parallel else fetcher
        try:
            items = _search_one(
                name, qtext, config, limit, local, pages=config.search_pages
            )
            # An engine that split a Chinese phrase into characters returns
            # the dictionary page of the first one; drop it before it can
            # pad the list or inflate the per-engine count.
            items = [
                item
                for item in items
                if not looks_like_character_page(item.get("title", ""), query)
                and not looks_like_dictionary_page(item, query)
            ]
            entry.update(
                ok=True,
                status="ok" if items else "empty",
                results=len(items),
                ms=round((time.monotonic() - started) * 1000),
            )
            return entry, items
        except Exception as exc:  # one engine failing must not kill the query
            errors.append(f"{name}: {exc}")
            entry.update(
                ok=False,
                status=_engine_failure_status(exc),
                results=0,
                error=str(exc),
                ms=round((time.monotonic() - started) * 1000),
            )
            return entry, None
        finally:
            if parallel:
                local.close()

    def collect(names: list[str], fallback: bool = False, qtext: str = query) -> None:
        if parallel and len(names) > 1:
            with ThreadPoolExecutor(max_workers=len(names)) as pool:
                outcomes = list(pool.map(lambda n: run_engine(n, fallback, qtext), names))
        else:
            outcomes = [run_engine(name, fallback, qtext) for name in names]
        for entry, items in outcomes:
            if items is not None:
                groups.append((entry["engine"], items))
            if report is not None:
                report.append(entry)

    try:
        collect(engines)
        if fallback_engines and (not groups or _thin_results(groups, limit)):
            collect(fallback_engines, fallback=True)
        # A thin first pass is often a formatting mismatch rather than a
        # missing topic. One simplified variant costs two or three more
        # requests and is skipped entirely when the first pass was healthy, or
        # when the caller pinned a single engine on purpose.
        if groups and engine in ("auto", "all") and _thin_results(groups, limit):
            for variant in query_variants(query)[1:]:
                collect(engines, fallback=True, qtext=variant)
    finally:
        if own_fetcher:
            fetcher.close()

    if not groups:
        if remaining_budget(config) <= 0:
            # Every engine died for the same reason: the action had no time
            # left.  Report that, not a generic "all engines failed", so the
            # caller does not retry a search that cannot finish.
            raise BudgetExceeded(
                "search stopped at the action's wall-clock budget: "
                + ("; ".join(errors) or "no engine answered")
            )
        raise FetchError("all search engines failed: " + "; ".join(errors) or "no engine available")

    # Rank even when only one engine answered.  The old single-group path
    # returned engine order untouched, which is how an Excel INDIRECT tutorial
    # could sit third for an "indirect prompt injection" query.
    merged = merge_search_results(groups, query, limit=limit)
    # When the engines answered with nothing authoritative, the official page
    # for a known topic is usually absent from their index even though it
    # exists.  Add the small curated set (Python asyncio, Go, Rust, MDN, Wi-Fi,
    # China policy) as clearly-labelled rows and rank them with everything else.
    needs_official = _lacks_authority(merged[:limit]) or bool(
        re.search(r"(?<!\d)10\.\d{4,9}/", query)
    )
    if engine in ("auto", "all") and needs_official:
        official = _official_candidates(query)
        if official:
            merged = merge_search_results(
                groups + [("official-entry", official)], query, limit=limit
            )
    final = diversify_results(
        dedupe_syndicated(dedupe_results(merged, limit=max(limit * 3, limit))),
        limit=limit,
    )
    annotate_results(final, query)
    before_filter = len(final)
    # When enough real answers exist, do not pad the list with results that
    # matched one word or the wrong language.  With only one or two relevant
    # hits the unrelated rows stay at the bottom and a warning names them.
    # Keep three kinds of row: textually relevant, deliberately targeted at
    # the topic, and authoritative.  A docs page in English will not match
    # Chinese bigrams, but dropping it in favour of a content farm is exactly
    # the failure this filter used to cause.
    relevant = [
        item
        for item in final
        if item.get("relevance")
        or item.get("targeted")
        or item.get("authority_tier")
        in ("primary", "official", "academic", "reference")
    ]
    if len(relevant) >= min(3, limit):
        final = relevant
    if quality is not None:
        quality["returned_before_filter"] = before_filter
        quality["dropped_off_topic"] = max(0, before_filter - len(final))
    if cache_path is not None:
        _write_search_cache(cache_path, final, report, quality, config.input_gate)
    return final


def _engine_failure_status(exc: BaseException) -> str:
    """Classify one engine failure for the machine-readable report.

    A caller in a hostile network needs to tell an empty result from a block,
    a timeout and a parser change.  The old ``ok: false`` plus free text hid
    that distinction, which made a blocked engine look like a thin topic.
    """

    text = f"{type(exc).__name__}: {exc}".lower()
    if isinstance(exc, SearchParseDrift):
        return "parser_drift"
    if any(word in text for word in ("timeout", "timed out", "time out")):
        return "timeout"
    if "robots" in text:
        return "robots_denied"
    if any(
        word in text
        for word in ("verification", "antispider", "captcha", "blocked", "forbidden")
    ):
        return "blocked"
    if any(word in text for word in ("parse", "decode", "json", "xml", "unexpected")):
        return "parse_error"
    return "error"


def _thin_results(groups: list[tuple[str, list[dict[str, str]]]], limit: int) -> bool:
    """True when the engines answered with fewer than a useful number of hits.

    Three is the floor: below it a caller almost always has to run a second
    query by hand.  The check counts distinct URLs, not raw rows, because one
    engine repeats the same result across pages.
    """

    items = dedupe_results(
        [item for _, group in groups for item in group], limit=max(limit, 3)
    )
    return len(items) < min(limit, 3)


def is_360_blocked(html: str) -> bool:
    """True when so.com answered with a verification page instead of results.

    The page is small and has no result list; a real result page always carries
    ``res-list``. Only used to report the engine honestly, never to retry past
    the check.
    """

    lowered = (html or "").lower()
    if not lowered or "res-list" in lowered or len(html) > 60000:
        return False
    if any(marker in html for marker in ("安全验证", "人机验证", "请输入验证码", "访问异常", "滑动验证")):
        return True
    return "验证" in html and len(html) < 12000


_NO_RESULTS_MARKERS = (
    "没有找到",
    "未找到相关",
    "没有相关",
    "暂无相关",
    "找不到相关",
    "no results",
    "did not match any",
)


def looks_like_parse_drift(html: str) -> bool:
    """A large page with no result structure and no "nothing found" note.

    Engines change markup without warning. When that happens the parser used to
    return an empty list, which is indistinguishable from "this topic has no
    results". A page this large that does not say so is a parser problem.
    """

    text = str(html or "")
    if len(text) < 20000:
        return False
    lowered = text.lower()
    return not any(marker in lowered for marker in _NO_RESULTS_MARKERS)


def _search_one(
    name: str,
    query: str,
    config: FetchConfig,
    limit: int,
    fetcher: HttpFetcher,
    pages: int = 1,
) -> list[dict[str, str]]:
    quoted = urllib.parse.quote_plus(query)
    pages = max(1, pages)
    # Search endpoints are query interfaces, not target pages. They still get
    # a policy: respect (default) refuses a disallowed endpoint, warn reads it
    # and marks the override, ignore skips the check. MCP force-sets respect.
    query_fetch = {
        "check_robots": config.query_robots != "ignore",
        "robots_policy": config.query_robots,
    }
    collected: list[dict[str, str]] = []

    for page in range(1, pages + 1):
        if name == "duckduckgo" and page > 1:
            break
        if name == "360":
            response = fetcher.fetch(
                _SO_360.format(query=quoted, page=page), **query_fetch
            )
            if is_360_blocked(response.text):
                raise FetchError("360 returned a verification page; wait and retry later")
            found = parse_360_html(response.text, limit=limit)
            if not found and page == 1 and looks_like_parse_drift(response.text):
                raise SearchParseDrift(
                    f"360 returned {len(response.text) // 1024} KB without a result "
                    "list; its markup may have changed"
                )
        elif name == "sogou":
            response = fetcher.fetch(
                _SOGOU.format(query=quoted, page=page), **query_fetch
            )
            if is_sogou_blocked(response.text):
                raise FetchError("Sogou returned a verification page (antispider)")
            parsed = parse_sogou_html(
                response.text, base="https://www.sogou.com/", limit=limit
            )
            if not parsed and page == 1 and looks_like_parse_drift(response.text):
                raise SearchParseDrift(
                    f"Sogou returned {len(response.text) // 1024} KB without a result "
                    "list; its markup may have changed"
                )
            found = resolve_sogou_results(parsed, fetcher, limit=limit)
        elif name == "weixin":
            response = fetcher.fetch(
                _WEIXIN.format(query=quoted, page=page), **query_fetch
            )
            if is_sogou_blocked(response.text):
                raise FetchError("weixin.sogou.com returned a verification page (antispider)")
            parsed = parse_weixin_html(
                response.text, base="https://weixin.sogou.com/", limit=limit
            )
            if not parsed and page == 1 and looks_like_parse_drift(response.text):
                raise SearchParseDrift(
                    f"weixin.sogou.com returned {len(response.text) // 1024} KB without "
                    "a result list; its markup may have changed"
                )
            found = resolve_sogou_results(parsed, fetcher, limit=limit)
        elif name == "duckduckgo":
            response = fetcher.fetch(_DDG_HTML.format(query=quoted), **query_fetch)
            found = parse_ddg_html(response.text, limit=limit)
        else:
            first = 1 + (page - 1) * 10
            # Bing: RSS is cheaper and gives direct URLs; HTML is the fallback.
            try:
                response = fetcher.fetch(
                    _BING_RSS.format(query=quoted, count=limit, first=first),
                    **query_fetch,
                )
                found = parse_bing_rss(response.text, limit=limit)
            except FetchError:
                found = []
            if not found:
                response = fetcher.fetch(
                    _BING_HTML.format(query=quoted, count=limit, first=first),
                    **query_fetch,
                )
                found = parse_bing_html(response.text, limit=limit)
                if not found and page == 1 and looks_like_parse_drift(response.text):
                    raise SearchParseDrift(
                        f"Bing returned {len(response.text) // 1024} KB without a "
                        "result list; its markup may have changed"
                    )

        if not found:
            break
        collected.extend(found)
        collected = dedupe_results(collected, limit=limit * pages)
        if len(collected) >= limit * pages:
            break

    return collected[: limit * pages]


def _query_tokens(query: str) -> list[str]:
    return [token.lower() for token in re.split(r"[\s,，;；|]+", query.strip()) if token]


def result_coverage(result: dict[str, str], tokens: list[str]) -> float:
    """Fraction of query tokens present in title/snippet/url (0..1)."""

    if not tokens:
        return 0.0
    haystack = " ".join(
        (result.get("title", ""), result.get("snippet", ""), result.get("url", ""))
    ).lower()
    return sum(1 for token in tokens if token in haystack) / len(tokens)


def _content_tokens(query: str) -> list[str]:
    """Query terms that carry meaning; stopwords and one-letter words are noise.

    Chinese is not whitespace-separated.  A long CJK run is expanded into
    character bigrams for matching; a mixed token carrying digits (``2026年11月``)
    stays whole because the date is itself the searchable unit.  This is not a
    word segmenter, but it stops a whole sentence from becoming one token that
    no result can ever match.
    """

    tokens = _query_tokens(query)
    content: list[str] = []
    for token in tokens:
        if token in _QUERY_STOPWORDS or len(token) < 2:
            continue
        if re.search(r"\d", token):
            content.append(token)
            continue
        if not _CJK_RE.search(token):
            content.append(token)
            continue
        for run in re.findall(
            r"[㐀-䶿一-鿿豈-﫿぀-ヿ가-힯]+"
            r"|[A-Za-z0-9]+",
            token,
        ):
            if _CJK_RE.search(run):
                if len(run) <= 3:
                    content.append(run)
                else:
                    content.extend(run[index : index + 2] for index in range(len(run) - 1))
            elif len(run) >= 2:
                content.append(run.lower())
    return list(dict.fromkeys(content)) or tokens


_LATIN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9+#.-]*")


def _stem_token(token: str) -> str:
    """A deliberately small English stemmer for matching, not display.

    ``injections`` and ``injection`` should meet; a full Porter stemmer would
    also merge unrelated words and make the relevance check harder to explain.
    Tokens containing CJK or punctuation are returned unchanged.
    """

    value = token.lower()
    if not re.fullmatch(r"[a-z][a-z0-9+-]*", value) or len(value) <= 4:
        return value
    if value.endswith("ies"):
        return value[:-3] + "y"
    if value.endswith("ing") and len(value) > 5:
        return value[:-3]
    if value.endswith("ed") and len(value) > 4:
        return value[:-2]
    if value.endswith("sses"):
        return value[:-2]
    if value.endswith(("ches", "shes", "xes", "zes", "oes")):
        return value[:-2]
    if value.endswith("s") and not value.endswith("ss"):
        return value[:-1]
    return value


def _stems(text: str) -> set[str]:
    return {_stem_token(word) for word in _LATIN_WORD_RE.findall(text.lower())}


def _token_in_text(token: str, text: str, stems: set[str]) -> bool:
    token = (token or "").lower()
    if token and token in text:
        return True
    return bool(re.fullmatch(r"[a-z][a-z0-9+-]*", token)) and _stem_token(token) in stems


def _script_stats(text: str) -> tuple[int, int]:
    """Return ``(CJK characters, Latin words)`` for a language sanity check."""

    value = str(text or "")
    return (
        len(_CJK_RE.findall(value)),
        len(re.findall(r"[A-Za-z]{2,}", value)),
    )


_INTENT_PATTERNS: dict[str, re.Pattern[str]] = {
    "news": re.compile(
        r"新闻|资讯|最新|今日|今天|本周|本月|今年|刚刚|发布会|财报|营收|股价|"
        r"202[4-9]年|\bnews\b|\bupdate\b",
        re.I,
    ),
    "comparison": re.compile(
        r"对比|比较|区别|差异|怎么选|如何选|哪个好|哪个更|优缺点|取舍|"
        r"\bvs\.?\b|\bversus\b|\bcomparison\b|\bcompare\b|\bbetter\b|\bchoose\b",
        re.I,
    ),
    "technical": re.compile(
        r"python|javascript|typescript|java|golang|rust|asyncio|api|sdk|cli|"
        r"http|json|sql|docker|kubernetes|git|linux|regex|报错|异常|安装|配置|"
        r"函数|接口|依赖|编译|代码|文档|版本|任务组|协程",
        re.I,
    ),
    "policy": re.compile(
        r"法规|法律|政策|合规|监管|标准|条例|法案|司法|欧盟|ai act|gdpr|"
        r"regulation|compliance|\blaw\b|\bact\b",
        re.I,
    ),
    "howto": re.compile(
        r"怎么办|咋办|怎么解决|如何解决|修复|连不上|打不开|用不了|设置|教程|"
        r"步骤|方法|技巧|how to|fix|troubleshoot|setup|repair",
        re.I,
    ),
    "research": re.compile(
        r"arxiv|论文|文献|综述|survey|paper|study|research|academic|acl|ieee|acm",
        re.I,
    ),
    "factual": re.compile(
        r"是谁|多少|哪年|何时|什么时候|定义|作者|创始人|营收|人口|面积|"
        r"what is|who is|when|how many|definition",
        re.I,
    ),
}
_INTENT_ORDER = (
    "news",
    "policy",
    "comparison",
    "technical",
    "howto",
    "research",
    "factual",
    "general",
)
_INTENT_STRONG_SIGNALS = {
    "comparison": ("怎么选", "如何选", "哪个好", "对比", "vs"),
    "howto": ("怎么办", "咋办", "连不上", "打不开", "怎么解决"),
    "factual": ("是谁", "的作者", "多少", "定义"),
    "policy": ("法规", "合规", "监管", "ai act"),
    "news": ("新闻", "最新", "今天", "本月"),
    "technical": ("报错", "异常", "api", "sdk", "asyncio"),
}


def classify_intent(query: str) -> dict[str, Any]:
    """Classify what kind of source will actually answer ``query``.

    Free and deterministic: a small keyword vote, with a few strong phrases
    counted twice.  It is deliberately conservative — ``general`` is a valid
    answer, and authority weighting keeps working without it.
    """

    text = (query or "").lower()
    scores: dict[str, int] = {}
    signals: dict[str, list[str]] = {}
    for name, pattern in _INTENT_PATTERNS.items():
        matches = pattern.findall(text)
        if matches:
            scores[name] = len(matches)
            signals[name] = list(dict.fromkeys(item.lower() for item in matches))[:5]
    for name, phrases in _INTENT_STRONG_SIGNALS.items():
        for phrase in phrases:
            if phrase in text:
                scores[name] = scores.get(name, 0) + 1
                signals.setdefault(name, []).append(phrase)
    if not scores:
        return {"intent": "general", "confidence": 0.3, "signals": []}
    best = max(
        scores,
        key=lambda name: (scores[name], -_INTENT_ORDER.index(name)),
    )
    confidence = min(0.95, round(0.45 + 0.1 * scores[best], 2))
    return {
        "intent": best,
        "confidence": confidence,
        "signals": list(dict.fromkeys(signals.get(best, [])))[:5],
    }


_AUTHORITY_TIERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "primary",
        (
            "docs.python.org",
            "developer.mozilla.org",
            "go.dev",
            "rust-lang.org",
            "nodejs.org",
            "developer.apple.com",
            "learn.microsoft.com",
            "support.microsoft.com",
            "kubernetes.io",
            "docs.docker.com",
            "postgresql.org",
            "nginx.org",
            "apache.org",
            "w3.org",
            "ietf.org",
            "unicode.org",
            "docs.github.com",
            "docs.aws.amazon.com",
            "cloud.google.com",
            "developer.android.com",
            "docs.rs",
            "pkg.go.dev",
            "docs.kernel.org",
            "man7.org",
            "docs.oracle.com",
            "dev.mysql.com",
            "redis.io",
            "docs.mongodb.com",
            "support.google.com",
        ),
    ),
    (
        "official",
        (
            "gov.cn",
            "gov",
            "europa.eu",
            "sec.gov",
            "nist.gov",
            "who.int",
            "worldbank.org",
            "un.org",
            "nvidia.com",
            "openai.com",
            "anthropic.com",
        ),
    ),
    (
        "academic",
        (
            "arxiv.org",
            "aclanthology.org",
            "openreview.net",
            "semanticscholar.org",
            "pubmed.ncbi.nlm.nih.gov",
            "nature.com",
            "science.org",
            "springer.com",
            "sciencedirect.com",
            "ieee.org",
            "acm.org",
            "plos.org",
            "biorxiv.org",
            "europepmc.org",
            "ssrn.com",
            "jstor.org",
            "cell.com",
            "thelancet.com",
            "bmj.com",
        ),
    ),
    (
        "media",
        (
            "reuters.com",
            "bloomberg.com",
            "ft.com",
            "wsj.com",
            "nytimes.com",
            "bbc.com",
            "bbc.co.uk",
            "caixin.com",
            "yicai.com",
            "cls.cn",
            "nbd.com.cn",
            "stcn.com",
            "thepaper.cn",
            "jiemian.com",
            "chinanews.com.cn",
            "finance.sina.com.cn",
            "xinhuanet.com",
            "people.com.cn",
            "apnews.com",
            "theguardian.com",
            "nikkei.com",
        ),
    ),
    (
        "reference",
        (
            "wikipedia.org",
            "britannica.com",
            "imdb.com",
            "themoviedb.org",
        ),
    ),
    (
        "community",
        (
            "stackoverflow.com",
            "stackexchange.com",
            "github.com",
            "reddit.com",
            "news.ycombinator.com",
            "zhihu.com",
            "cnblogs.com",
            "medium.com",
            "dev.to",
            "quora.com",
            "segmentfault.com",
            "v2ex.com",
            "juejin.cn",
        ),
    ),
    (
        "low",
        (
            "csdn.net",
            "php.cn",
            "doc88.com",
            "docin.com",
            "wenku.baidu.com",
            "360doc.com",
            "book118.com",
            "jianshu.com",
            "toutiao.com",
            "sohu.com",
            "baijiahao.baidu.com",
            "zhidao.baidu.com",
            "pipixue.com",
            "shuashuati.com",
            "huatu.com",
            "zupu.cn",
        ),
    ),
)
_AUTHORITY_BASE = {
    "primary": 0.18,
    "official": 0.18,
    "academic": 0.16,
    "media": 0.10,
    "reference": 0.06,
    "community": 0.05,
    "low": -0.16,
    "unknown": 0.0,
}
_AUTHORITY_MULTIPLIER = {
    "technical": {
        "primary": 1.3,
        "official": 0.8,
        "academic": 0.9,
        "media": 0.4,
        "reference": 0.6,
        "community": 0.9,
        "low": 1.2,
        "unknown": 1.0,
    },
    "news": {
        "primary": 0.4,
        "official": 0.9,
        "academic": 0.4,
        "media": 1.4,
        "reference": 0.4,
        "community": 0.3,
        "low": 1.0,
        "unknown": 1.0,
    },
    "comparison": {
        "primary": 0.8,
        "official": 0.6,
        "academic": 0.8,
        "media": 0.5,
        "reference": 0.6,
        "community": 1.0,
        "low": 1.2,
        "unknown": 1.0,
    },
    "policy": {
        "primary": 0.6,
        "official": 1.3,
        "academic": 1.0,
        "media": 0.8,
        "reference": 0.7,
        "community": 0.4,
        "low": 1.2,
        "unknown": 1.0,
    },
    "howto": {
        "primary": 1.3,
        "official": 1.0,
        "academic": 0.5,
        "media": 0.4,
        "reference": 0.6,
        "community": 1.0,
        "low": 0.8,
        "unknown": 1.0,
    },
    "factual": {
        "primary": 1.0,
        "official": 1.2,
        "academic": 1.1,
        "media": 0.9,
        "reference": 1.1,
        "community": 0.6,
        "low": 1.0,
        "unknown": 1.0,
    },
    "research": {
        "primary": 0.9,
        "official": 0.7,
        "academic": 1.4,
        "media": 0.4,
        "reference": 0.6,
        "community": 0.6,
        "low": 1.2,
        "unknown": 1.0,
    },
    "general": {tier: 1.0 for tier in _AUTHORITY_BASE},
}


def authority_for(host: str, intent: str = "general") -> dict[str, Any]:
    """Return an explicit source-authority tier and a small ranking bonus."""

    host = (host or "").lower().lstrip(".")
    tier = "unknown"
    for name, suffixes in _AUTHORITY_TIERS:
        if any(host == suffix or host.endswith("." + suffix) for suffix in suffixes):
            tier = name
            break
    multiplier = _AUTHORITY_MULTIPLIER.get(
        intent, _AUTHORITY_MULTIPLIER["general"]
    ).get(tier, 1.0)
    score = _AUTHORITY_BASE[tier] * multiplier
    return {
        "tier": tier,
        "score": round(score, 3),
        "intent": intent,
    }


_QA_DUMP_TITLE_RE = re.compile(
    r"题库|试题|单选题|多选题|判断题|选择题|参考答案|正确答案|答案是什么|考试题|"
    r"刷刷题|作业帮|模拟题|练习册"
)
_QA_DUMP_PATH_RE = re.compile(r"/(?:tiku|ti|timu|question|ask)(?:/|$)", re.I)


def looks_like_qa_dump(result: dict[str, Any]) -> bool:
    """True for a quiz / answer-key page rather than an article.

    These pages rank well because they repeat the question verbatim, then list
    four options without an explanation.  They are a poor answer for an agent:
    the snippet usually contains every query word and none of the evidence.
    The check is deliberately narrow — a news or documentation page that says
    "试题" in passing is unaffected.
    """

    title = str(result.get("title") or "")
    if _QA_DUMP_TITLE_RE.search(title):
        return True
    try:
        parts = urllib.parse.urlsplit(str(result.get("url") or ""))
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    path = parts.path or ""
    if _QA_DUMP_PATH_RE.search(path) and (
        host.endswith((".edu.cn", "huatu.com", "pipixue.com", "shuashuati.com"))
        or "tiku" in host
        or "quiz" in host
    ):
        return True
    return False


def _query_year(query: str) -> str:
    match = re.search(r"\b(20\d{2})\b|(20\d{2})年", str(query or ""))
    if not match:
        return ""
    return match.group(1) or match.group(2) or ""


# Words a title uses when it addresses the *intent* of a question, not just
# its topic.  A comparison query is better served by a page that compares, and
# a how-to by a page that gives steps; this is a small, explicit vocabulary
# rather than a learned model.
_INTENT_CUES: dict[str, tuple[str, ...]] = {
    "comparison": (
        "对比", "区别", "比较", "怎么选", "如何选", "选型", "差异", "优劣",
        "vs", "versus", "comparison", "compare", "tradeoff",
    ),
    "howto": (
        "教程", "指南", "如何", "步骤", "方法", "怎么", "guide", "tutorial",
        "how to", "walkthrough", "example",
    ),
    "factual": (
        "营收", "收入", "数据", "统计", "财报", "官方", "公告", "定义",
        "是什么", "多少", "annual report", "official",
    ),
    "news": ("最新", "发布", "宣布", "本周", "今日", "今年", "本月"),
    "technical": (
        "文档", "documentation", "reference", "api", "示例", "example",
        "specification", "规范",
    ),
    "policy": ("政策", "条例", "法规", "条款", "官方", "act", "regulation"),
    "research": ("论文", "paper", "survey", "研究", "review", "arxiv"),
}


def _intent_cue(title: str, intent: str) -> float:
    cues = _INTENT_CUES.get(intent) or ()
    lowered = (title or "").lower()
    if not lowered or not cues:
        return 0.0
    return 0.04 if any(cue in lowered for cue in cues) else 0.0


def _keyword_in_text(keyword: str, text: str) -> bool:
    needle = re.sub(r"[\s_-]+", "", str(keyword or "").lower())
    haystack = re.sub(r"[\s_-]+", "", str(text or "").lower())
    return len(needle) >= 2 and needle in haystack


def _official_candidates(query: str) -> list[dict[str, Any]]:
    """Curated official rows for a topic whose docs the engines will not index.

    The free engines answer a technical Chinese question with content farms
    because that is what they have crawled.  The official page exists; it is
    just not in the top eight.  This reuses the same small entry-point map the
    ``research`` action uses, adds at most three rows, and marks every one as
    ``source: "official-entry"`` so a caller can tell it from an organic hit.
    No extra request is made here; the rows are links, not fetched pages.

    A match on the group keyword is not enough: the page's own path must carry
    the term too (``asyncio`` for the asyncio page), otherwise a query that
    merely names the language would get an unrelated chapter of its docs.
    """

    try:
        from . import research as _research
    except Exception:  # pragma: no cover - research is part of the package
        return []
    lowered = (query or "").lower()
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(url: str) -> None:
        if not url or url in seen or len(rows) >= 3:
            return
        seen.add(url)
        try:
            parts = urllib.parse.urlsplit(url)
        except ValueError:
            return
        label = (parts.netloc + parts.path).strip("/") or parts.netloc
        rows.append(
            {
                "title": label,
                "url": url,
                "snippet": "",
                "source": "official-entry",
                "targeted": True,
            }
        )

    for keywords, urls in getattr(_research, "_OFFICIAL_ENTRY_POINTS", ()):
        matched = [keyword for keyword in keywords if _research._mentions(lowered, keyword)]
        if not matched:
            continue
        for url in urls:
            parts = urllib.parse.urlsplit(url)
            path = parts.path.strip("/")
            # A chapter page must name the topic in its path.  A homepage may
            # name it in the host (``artificialintelligenceact.eu``), and the
            # host may carry a term from the group that the query paraphrased.
            if path:
                keep = any(_keyword_in_text(keyword, path) for keyword in matched)
            else:
                keep = any(_keyword_in_text(keyword, parts.netloc) for keyword in keywords)
            if keep:
                add(url)
    site = _research._official_site(query)
    contact_paths = getattr(_research, "_OFFICIAL_CONTACT_PATHS", {})
    if site and (site in contact_paths or re.search(r"官网|官方网站|official site|about us", lowered)):
        add(f"https://{site}/")
        for path in contact_paths.get(site, ()):
            add(f"https://{site}{path}")
    # A DOI names one document; resolving it is the official route and costs
    # no search-engine query.
    doi = re.search(r"(?<!\d)(10\.\d{4,9}/[^\s\"'<>]+)", query or "")
    if doi:
        add("https://doi.org/" + doi.group(1).rstrip(".,;"))
    return rows


def _lacks_authority(results: list[dict[str, Any]]) -> bool:
    """True when no authoritative result actually addresses the query.

    An official homepage that surfaced for a Chinese question is not an
    answer; the chapter that is, if it exists, is worth adding.
    """

    return not any(
        str(item.get("authority_tier") or "") in ("primary", "official", "academic")
        and (item.get("relevance") or item.get("targeted"))
        for item in results
    )


def result_match(
    result: dict[str, str], query: str, tokens: Optional[list[str]] = None
) -> dict[str, Any]:
    """Grade how well one search result answers ``query``.

    A title is not a match just because the URL contains one query word.  The
    result must either contain the full phrase or at least two meaningful query
    terms with half the query covered.  A Chinese page that merely repeats one
    English product name does not pass an English four-word query; it is marked
    with ``language_match: false`` and ranked below real answers.
    """

    tokens = tokens if tokens is not None else _content_tokens(query)
    haystack = " ".join(
        (result.get("title", ""), result.get("snippet", ""))
    ).lower()
    title = (result.get("title") or "").lower()
    stems = _stems(haystack)
    title_stems = _stems(title)
    matched = [token for token in tokens if _token_in_text(token, haystack, stems)]
    coverage = len(matched) / len(tokens) if tokens else 0.0
    title_hits = (
        sum(1 for token in tokens if _token_in_text(token, title, title_stems)) / len(tokens)
        if tokens
        else 0.0
    )
    phrase = " ".join((query or "").lower().split())
    exact = bool(phrase and phrase in haystack)
    title_exact = bool(phrase and title.strip() == phrase)
    cjk_query = any(_CJK_RE.search(token) for token in tokens)
    # A CJK query has no word boundaries, so its tokens are character bigrams
    # and full coverage is the wrong bar: an eight-character question has seven
    # bigrams, and a correct title often carries only a few of them.  Requiring
    # several *overlapping* pieces is the useful signal there; Latin queries
    # keep the stricter coverage rule.
    required = 1 if len(tokens) <= 1 else (3 if cjk_query and len(tokens) >= 8 else 2)
    if cjk_query:
        relevant = exact or len(matched) >= required
    else:
        relevant = exact or (len(matched) >= required and coverage >= 0.5)

    query_cjk, query_latin = _script_stats(query)
    result_cjk, result_latin = _script_stats(haystack)
    language_match = True
    # Latin query, overwhelmingly Chinese result that does not carry the query
    # terms.  This is the Excel INDIRECT failure mode: one English product name
    # in a Chinese tutorial is not an answer to an English concept query.
    if query_latin >= 2 and query_cjk == 0:
        if (
            result_cjk >= 8
            and result_latin < max(2, len(tokens))
            and coverage < 0.5
        ):
            language_match = False
    # A Chinese query answered by an unrelated English page.
    elif query_cjk >= 2 and query_latin == 0:
        if result_latin >= 8 and result_cjk < 4 and coverage < 0.5:
            language_match = False

    return {
        "coverage": round(coverage, 3),
        "title_coverage": round(title_hits, 3),
        "matched_terms": matched,
        "exact": exact,
        "title_exact": title_exact,
        "relevant": relevant,
        "language_match": language_match,
    }


def is_ephemeral_url(url: str) -> bool:
    """True for a time-signed WeChat search link.

    Sogou's WeChat index returns ``mp.weixin.qq.com/s?src=11&timestamp=...``
    links whose signature expires.  They are usable as a one-time lead, not as
    a citation target.
    """

    parsed = urllib.parse.urlsplit(url or "")
    host = (parsed.hostname or "").lower()
    if host != "mp.weixin.qq.com":
        return False
    query = urllib.parse.parse_qs(parsed.query)
    return bool(query.get("signature") or query.get("timestamp"))


def annotate_results(results: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    """Attach relevance and authority fields in place and return the same list."""

    tokens = _content_tokens(query)
    intent = classify_intent(query)
    for item in results:
        details = result_match(item, query, tokens)
        host = urllib.parse.urlsplit(item.get("url", "")).netloc
        authority = authority_for(host, intent["intent"])
        item.update(
            coverage=details["coverage"],
            matched_terms=details["matched_terms"],
            relevance=details["relevant"],
            language_match=details["language_match"],
            authority_tier=authority["tier"],
            authority_score=authority["score"],
            intent=intent["intent"],
            ephemeral=is_ephemeral_url(item.get("url", "")),
        )
    return results


def _freshness_bonus(text: str) -> float:
    """Prefer results whose snippet carries a recent year."""

    years = [int(match) for match in re.findall(r"\b(20\d{2})\b", text or "")]
    if not years:
        return 0.0
    newest = max(years)
    current = datetime.now(timezone.utc).year
    if newest >= current:
        return 0.06
    if newest == current - 1:
        return 0.03
    return 0.0


def query_variants(query: str) -> list[str]:
    """Return the original query and at most one simplified variant.

    Only used when the first pass came back thin. It strips quotes and common
    English stopwords, and joins a spaced CJK query, because result pages treat
    those two forms differently.
    """

    base = (query or "").strip()
    if not base:
        return []
    variants = [base]
    simplified = re.sub(r"[\"'“”‘’]", " ", base)
    simplified = re.sub(r"[\s,，;；|、]+", " ", simplified).strip()
    tokens = [
        token
        for token in simplified.split()
        if token.lower() not in _QUERY_STOPWORDS
    ]
    candidate = " ".join(tokens).strip()
    if candidate and candidate.lower() != base.lower():
        variants.append(candidate)
    if re.search(r"[㐀-鿿]", base) and " " in base:
        joined = re.sub(r"\s+", "", base)
        if joined and joined not in variants:
            variants.append(joined)
    return variants[:2]


_QUERY_STOPWORDS = {
    "a",
    "an",
    "the",
    "of",
    "for",
    "to",
    "in",
    "on",
    "and",
    "or",
    "with",
    "about",
    "please",
    "如何",
    "怎么",
    "什么",
    "怎样",
}


def diversify_results(
    results: list[dict[str, str]], limit: int, per_host: int = 2
) -> list[dict[str, str]]:
    """Keep at most ``per_host`` results per host, one host per slot first.

    A single host that dominates the list (WeChat, one content farm) no longer
    crowds out every other source.  Within the first ``limit`` slots, a host
    gets one entry before any host gets a second, but only when that entry can
    carry its weight: a result that is neither relevant nor targeted waits in
    the second phase, so an off-topic host cannot displace a relevant repeat.
    When too few hosts answered, the deferred and overflow rows fill the list.
    """

    primary: list[dict[str, str]] = []
    deferred: list[dict[str, str]] = []
    overflow: list[dict[str, str]] = []
    counts: dict[str, int] = {}
    for item in results:
        host = (urllib.parse.urlsplit(item.get("url", "")).netloc or "").lower()
        count = counts.get(host, 0)
        if count >= per_host:
            overflow.append(item)
            continue
        counts[host] = count + 1
        if count == 0 and (item.get("relevance") or item.get("targeted")):
            primary.append(item)
        else:
            deferred.append(item)
    if len(primary) >= limit:
        return primary[:limit]
    return (primary + deferred + overflow)[:limit]


_SEARCH_ENGINE_HOSTS = {
    "sogou.com",
    "www.sogou.com",
    "m.sogou.com",
    "weixin.sogou.com",
    "m.weixin.sogou.com",
    "so.com",
    "www.so.com",
    "m.so.com",
    "bing.com",
    "www.bing.com",
    "cn.bing.com",
    "baidu.com",
    "www.baidu.com",
    "m.baidu.com",
    "google.com",
    "www.google.com",
    "duckduckgo.com",
    "html.duckduckgo.com",
    "yandex.com",
    "yandex.ru",
}


_AD_QUERY_MARKERS = ("utm_query=", "utm_source=360", "src=360zrk", "360zrkp")


def looks_like_ad(url: str) -> bool:
    """True for a paid placement carrying the engine's own tracking string.

    A 360 ad result arrives as ``?utm_source=360zrkp&utm_query=<the query>``
    and sits near the top because it was bought, not because it answers.  The
    marker is specific to the engine's ad pipeline; ordinary UTM tags on a
    real article are left alone.
    """

    try:
        query = urllib.parse.urlsplit(str(url or "")).query.lower()
    except ValueError:
        return False
    return any(marker in query for marker in _AD_QUERY_MARKERS)


def _is_search_engine_page(url: str) -> bool:
    """True for a search engine's own result page, which is not an answer.

    One backend occasionally echoes a Sogou/360 results URL into its own list.
    Ranking it first would cite the search box instead of the source, so these
    intermediate pages are dropped before scoring.  Article hosts that merely
    live under a portal (``baijiahao.baidu.com``) are not in this set.
    """

    try:
        parts = urllib.parse.urlsplit(str(url or "").strip())
    except ValueError:
        return False
    host = (parts.hostname or "").lower().rstrip(".")
    if host not in _SEARCH_ENGINE_HOSTS:
        return False
    path = (parts.path or "").lower()
    query = (parts.query or "").lower()
    if any(
        marker in query
        for marker in ("query=", "q=", "wd=", "keyword=", "word=")
    ):
        return True
    return path.startswith(("/sogou", "/search", "/web", "/s", "/antispider"))


def merge_search_results(
    groups: list[tuple[str, list[dict[str, Any]]]],
    query: str,
    limit: int = 8,
) -> list[dict[str, Any]]:
    """Merge several engines by coverage, title match, authority and freshness.

    Engine order only breaks exact ties, so two engines that return the same
    page still produce one stable ordering.
    """

    tokens = _content_tokens(query)
    intent = classify_intent(query)
    rrf_by_url: dict[str, float] = {}
    for _, items in groups:
        for rank, item in enumerate(items):
            key = _canonical_url(item.get("url", ""))
            if key:
                rrf_by_url[key] = rrf_by_url.get(key, 0.0) + 1.0 / (60 + rank + 1)

    scored: list[tuple[float, int, int, dict[str, Any]]] = []
    for group_index, (name, items) in enumerate(groups):
        for rank, item in enumerate(items):
            if _is_search_engine_page(item.get("url", "")):
                continue
            candidate: dict[str, Any] = dict(item)
            candidate.setdefault("source", name)
            details = result_match(candidate, query, tokens)
            key = _canonical_url(candidate.get("url", ""))
            rrf = rrf_by_url.get(key, 0.0)
            host = urllib.parse.urlsplit(candidate.get("url", "")).netloc
            authority = authority_for(host, intent["intent"])
            freshness = _freshness_bonus(
                f"{candidate.get('title', '')} {candidate.get('snippet', '')}"
            )
            qa_dump = looks_like_qa_dump(candidate)
            ad = looks_like_ad(candidate.get("url", ""))
            year = _query_year(query)
            year_match = bool(
                year
                and year
                in f"{candidate.get('title', '')} {candidate.get('snippet', '')}"
            )
            # The engine's own ordering carries a signal that RRF alone throws
            # away: 360 puts the page it considers best first, and that is more
            # often right than wrong.  The prior is small enough that a real
            # coverage difference still wins.
            engine_rank = round(max(0.0, 0.045 - 0.0045 * min(rank, 10)), 3)
            cue = _intent_cue(str(candidate.get("title") or ""), intent["intent"])
            components = {
                "coverage": round(details["coverage"], 3),
                "title": round(details["title_coverage"], 3),
                "exact": bool(details["exact"]),
                "title_exact": bool(details["title_exact"]),
                "relevant": bool(details["relevant"]),
                "rrf": round(rrf, 4),
                "engine_rank": engine_rank,
                "intent_cue": round(cue, 3),
                "year_match": bool(year_match),
                "authority": round(float(authority["score"]), 3),
                "freshness": round(freshness, 3),
                "targeted": bool(candidate.get("targeted")),
                "qa_dump": qa_dump,
                "ad": ad,
                # A curated official page is in English on purpose; the
                # cross-language penalty exists to demote an unrelated page,
                # not the one this query was matched to.
                "language_penalty": (
                    0.0
                    if details["language_match"] or candidate.get("targeted")
                    else -0.35
                ),
            }
            candidate.update(
                coverage=details["coverage"],
                matched_terms=details["matched_terms"],
                relevance=details["relevant"],
                language_match=details["language_match"],
                rrf=round(rrf, 4),
                authority_tier=authority["tier"],
                authority_score=authority["score"],
                intent=intent["intent"],
                reliable=not qa_dump,
                rank_components=components,
                rank_reason=[
                    name
                    for name in (
                        "coverage",
                        "title",
                        "rrf",
                        "engine_rank",
                        "exact",
                        "title_exact",
                        "relevant",
                        "intent_cue",
                        "year_match",
                        "authority",
                        "freshness",
                        "targeted",
                        "qa_dump",
                        "ad",
                        "language_penalty",
                    )
                    if components[name]
                ],
            )
            score = (
                components["coverage"] * 0.5
                + components["title"] * 0.15
                + (0.15 if components["exact"] else 0.0)
                + (0.05 if components["title_exact"] else 0.0)
                + (0.2 if components["relevant"] else 0.0)
                + min(0.12, components["rrf"] * 3.0)
                + components["engine_rank"]
                + components["intent_cue"]
                + (0.04 if components["year_match"] else 0.0)
                + components["authority"]
                + components["freshness"]
                + (0.28 if components["targeted"] else 0.0)
                + (-0.14 if components["qa_dump"] else 0.0)
                + (-0.25 if components["ad"] else 0.0)
                + components["language_penalty"]
            )
            if not components["relevant"] and not components["targeted"]:
                score -= 0.15
            candidate["rank_score"] = round(score, 4)
            scored.append((score, group_index, rank, candidate))
    scored.sort(key=lambda entry: (-entry[0], entry[1], entry[2]))
    return [entry[3] for entry in scored[: max(limit * 3, limit)]]



def parse_360_html(html: str, limit: int = 8) -> list[dict[str, str]]:
    """Parse 360 Search organic results (``li.res-list``)."""

    soup = make_soup(html)
    results: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in soup.select("li.res-list"):
        anchor = item.select_one("h3 a") or item.select_one("a[data-mdurl]")
        if anchor is None:
            continue
        href = _attr_text(anchor, "data-mdurl") or _attr_text(anchor, "href")
        url = absolute_url(href, base="https://www.so.com/")
        if not url:
            continue
        host = urllib.parse.urlsplit(url).netloc.lower()
        if any(host == internal or host.endswith("." + internal) for internal in _360_INTERNAL_HOSTS):
            continue
        heading = item.select_one("h3")
        title = _clean_result_text(heading.get_text(" ", strip=True) if heading else "")
        if not title:
            continue
        snippet = ""
        for selector in (".res-desc", ".res-rich", ".res-comm-con", ".g-ellipsis2", ".mh-title"):
            node = item.select_one(selector)
            if node is not None:
                snippet = _clean_result_text(node.get_text(" ", strip=True))
                if snippet:
                    break
        if url in seen:
            continue
        seen.add(url)
        results.append({"title": title, "url": url, "snippet": snippet, "source": "360"})
        if len(results) >= limit:
            break
    return results


def is_sogou_blocked(html: str) -> bool:
    lowered = (html or "").lower()
    return "antispider" in lowered or (
        any(marker in html for marker in _SOGOU_BLOCK_MARKERS) and "vrwrap" not in lowered
    )


def parse_sogou_html(
    html: str, base: str = "https://www.sogou.com/", limit: int = 8
) -> list[dict[str, str]]:
    """Parse Sogou organic results (``div.vrwrap``)."""

    soup = make_soup(html)
    results: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in soup.select("div.vrwrap"):
        classes = " ".join(str(value) for value in (item.get("class") or []))
        if "hintBox" in classes:
            continue
        anchor = item.select_one("h3 a")
        if anchor is None:
            continue
        href = _attr_text(anchor, "href")
        url = absolute_url(href, base=base)
        if not url:
            continue
        heading = item.select_one("h3")
        title = _clean_result_text(heading.get_text(" ", strip=True) if heading else "")
        if not title:
            continue
        snippet = ""
        for selector in (".str_info", ".space-txt", ".fz-mid", ".text-layout", ".str-text"):
            node = item.select_one(selector)
            if node is not None:
                snippet = _clean_result_text(node.get_text(" ", strip=True))
                if snippet:
                    break
        if url in seen:
            continue
        seen.add(url)
        results.append({"title": title, "url": url, "snippet": snippet, "source": "sogou"})
        if len(results) >= limit:
            break
    return results


def _join_cjk(text: str) -> str:
    """Remove the spaces a highlight tag leaves inside a Chinese sentence.

    ``示例<em>名字</em>解析`` reads as "示例 名字 解析" once tags are replaced with
    spaces; Chinese text has no word spaces, so joining across CJK characters
    restores the original phrase without touching spaces between Latin words.
    """

    return re.sub(r"(?<=[㐀-䶿一-鿿])\s+(?=[㐀-䶿一-鿿])", "", text)


def parse_weixin_html(
    html: str, base: str = "https://weixin.sogou.com/", limit: int = 8
) -> list[dict[str, str]]:
    """Parse 搜狗微信 article results (``ul.news-list > li``).

    Each entry is one WeChat official-account article. The link is a Sogou
    ``/link?url=`` wrapper that resolves to ``mp.weixin.qq.com`` (handled by
    :func:`resolve_sogou_results`); the account name and publish date travel
    with the result so a caller can tell a lab's own post from a re-post.
    """

    soup = make_soup(html)
    results: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in soup.select("ul.news-list li"):
        anchor = item.select_one("h3 a")
        if anchor is None:
            continue
        href = _attr_text(anchor, "href")
        url = absolute_url(href, base=base)
        if not url:
            continue
        heading = item.select_one("h3")
        title = _join_cjk(_clean_result_text(heading.get_text(" ", strip=True) if heading else ""))
        if not title:
            continue
        snippet = ""
        node = item.select_one("p.txt-info")
        if node is not None:
            snippet = _join_cjk(_clean_result_text(node.get_text(" ", strip=True)))
        entry = {
            "title": title,
            "url": url,
            "snippet": snippet,
            "source": "weixin",
        }
        account = item.select_one("div.s-p span.all-time-y2") or item.select_one(
            "div.s-p a.account"
        )
        if account is not None:
            name = _clean_result_text(account.get_text(" ", strip=True))
            if name:
                entry["account"] = name
        stamp = re.search(r"timeConvert\('(\d+)'\)", str(item))
        if stamp:
            try:
                entry["date"] = time.strftime(
                    "%Y-%m-%d", time.localtime(int(stamp.group(1)))
                )
            except (OverflowError, OSError, ValueError):
                pass
        if url in seen:
            continue
        seen.add(url)
        results.append(entry)
        if len(results) >= limit:
            break
    return results


def resolve_sogou_results(
    results: list[dict[str, str]],
    fetcher: HttpFetcher,
    limit: int = 8,
) -> list[dict[str, str]]:
    """Resolve Sogou ``/link?url=`` wrappers to the real target URL."""

    resolved: list[dict[str, str]] = []
    for item in results[:limit]:
        url = item.get("url", "")
        if "sogou.com/link" in url or "/link?url=" in url:
            real = fetcher.resolve(url)
            if real and "sogou.com/link" not in real:
                item = dict(item)
                item["url"] = real
        resolved.append(item)
    return resolved


_TRACKING_QUERY = re.compile(
    r"^(?:utm_|gclid$|fbclid$|yclid$|spm$|ref$|source$|share_token$|"
    r"from$|mc_cid$|mc_eid$|igshid$)",
    re.I,
)


def _canonical_url(url: str) -> str:
    """A dedupe key for one URL, without tracking noise.

    Search engines return the same article as ``/a``, ``/a/``, ``/a#top`` and
    ``/a?utm_source=...``.  Keeping the display URL untouched is important;
    this key only decides whether two rows are the same result.
    """

    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parts = urllib.parse.urlsplit(raw)
        port = parts.port
    except ValueError:
        return raw
    if not parts.netloc:
        return raw
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        return raw
    if host.startswith("www."):
        host = host[4:]
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if port and not (
        (parts.scheme.lower() == "http" and port == 80)
        or (parts.scheme.lower() == "https" and port == 443)
    ):
        host = f"{host}:{port}"
    path = re.sub(r"/+", "/", parts.path or "/")
    if len(path) > 1:
        path = path.rstrip("/")
    if path.endswith("/amp"):
        path = path[:-4] or "/"
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    query = sorted(
        (key, value) for key, value in query if not _TRACKING_QUERY.match(key)
    )
    return urllib.parse.urlunsplit(
        (
            (parts.scheme or "https").lower(),
            host,
            path,
            urllib.parse.urlencode(query, doseq=True),
            "",
        )
    )


def dedupe_results(results: Iterable[dict[str, str]], limit: int = 8) -> list[dict[str, str]]:
    """Remove duplicate URLs and unusable titles while preserving rank order."""

    seen: set[str] = set()
    unique: list[dict[str, str]] = []
    for item in results:
        url = item.get("url", "")
        key = _canonical_url(url)
        if not url or key in seen:
            continue
        title = str(item.get("title") or "")
        # Engines sometimes answer a query with an anti-bot interstitial and
        # the "title" comes back as replacement characters or bare punctuation.
        # An entry with no title at all is left alone: other callers feed
        # dedupe_results bare URLs.
        if title and (looks_garbled(title) or not _USEFUL_TITLE_RE.search(title)):
            continue
        seen.add(key)
        unique.append(item)
        if len(unique) >= limit:
            break
    return unique


_TITLE_SITE_SUFFIX = re.compile(
    r"\s*[-_|—–]\s*(?:CSDN博客|CSDN|腾讯云开发者社区|博客园|知乎专栏|知乎|简书|"
    r"今日头条|新浪网|新浪科技|新浪财经|网易订阅|网易|搜狐|百度文库|微信公众号|掘金)"
    r"\s*$",
    re.I,
)


def _title_key(title: str) -> str:
    text = _TITLE_SITE_SUFFIX.sub("", str(title or ""))
    return re.sub(r"[^0-9A-Za-z㐀-鿿]+", "", text).lower()


def dedupe_syndicated(
    results: list[dict[str, Any]], limit: Optional[int] = None
) -> list[dict[str, Any]]:
    """Drop copies of the same article reposted by several portals.

    A repost is not another source: it is the same text under a weaker host.
    The first copy in ranked order is kept, so the better-scored (and usually
    better-authored) version survives.  Near-identical titles are compared by
    CJK/Latin bigram Jaccard; short titles are never merged.
    """

    kept: list[dict[str, Any]] = []
    keys: list[tuple[str, set[str]]] = []
    for item in results:
        key = _title_key(str(item.get("title") or ""))
        duplicate = False
        if len(key) >= 10:
            grams = {key[index : index + 2] for index in range(len(key) - 1)}
            for other, other_grams in keys:
                if key == other:
                    duplicate = True
                    break
                union = grams | other_grams
                if union and len(grams & other_grams) / len(union) >= 0.85:
                    duplicate = True
                    break
            if not duplicate:
                keys.append((key, grams))
        if not duplicate:
            kept.append(item)
            if limit is not None and len(kept) >= limit:
                break
    return kept


def _clean_result_text(value: Optional[str]) -> str:
    if not value:
        return ""
    text = html_lib.unescape(str(value))
    if "<" in text:
        text = BeautifulSoup(text, "html.parser").get_text(" ", strip=True)
    return re.sub(r"\s+", " ", text).strip()


def _attr_text(tag: Tag, name: str, default: str = "") -> str:
    """Read an HTML attribute as a plain string, tolerating list values."""

    value: Any = tag.attrs.get(name, default)
    if isinstance(value, list):
        return " ".join(str(item) for item in value).strip()
    if value is None:
        return default
    return str(value).strip()


def _int_attr(tag: Tag, name: str, default: int) -> int:
    """Read an integer HTML attribute with a safe fallback."""

    raw = _attr_text(tag, name)
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


def parse_bing_rss(xml_text: str, limit: int = 8) -> list[dict[str, str]]:
    """Parse a Bing ``format=rss`` response.

    The parser is only ever handed a metered search-engine response, but we
    still refuse documents that declare a DTD or custom entities.  This blocks
    XXE / entity-expansion payloads without pulling in a non-permitted XML
    library.
    """

    results: list[dict[str, str]] = []
    lowered = xml_text[:20_000].lower()
    if "<!doctype" in lowered or "<!entity" in lowered:
        return results
    try:
        root = ET.fromstring(xml_text.encode("utf-8") if isinstance(xml_text, str) else xml_text)
    except ET.ParseError:
        return results

    for item in root.iter():
        if not item.tag.lower().endswith("item"):
            continue
        title = _clean_result_text(_xml_text(item, "title"))
        link = (_xml_text(item, "link") or "").strip()
        description = _clean_result_text(_xml_text(item, "description"))
        if not link:
            continue
        url = absolute_url(_decode_bing_redirect(link), base=None)
        if not url:
            continue
        results.append({"title": title, "url": url, "snippet": description, "source": "bing"})
        if len(results) >= limit:
            break
    return results


def _xml_text(node: ET.Element, name: str) -> str:
    for child in node:
        if child.tag.lower().split("}")[-1] == name.lower():
            return child.text or ""
    return ""


def parse_bing_html(html: str, limit: int = 8) -> list[dict[str, str]]:
    """Parse the HTML Bing result list."""

    soup = make_soup(html)
    results: list[dict[str, str]] = []
    for block in soup.select("li.b_algo"):
        anchor = block.select_one("h2 a") or block.select_one("a")
        if not anchor:
            continue
        href = _attr_text(anchor, "href")
        url = absolute_url(_decode_bing_redirect(href), base="https://www.bing.com/")
        if not url:
            continue
        title = _clean_result_text(anchor.get_text(" ", strip=True))
        snippet_tag = block.select_one(".b_caption p") or block.select_one(".b_snippet")
        snippet = _clean_result_text(snippet_tag.get_text(" ", strip=True)) if snippet_tag else ""
        results.append({"title": title, "url": url, "snippet": snippet, "source": "bing"})
        if len(results) >= limit:
            break
    return results


def parse_ddg_html(html: str, limit: int = 8) -> list[dict[str, str]]:
    """Parse the DuckDuckGo HTML result page."""

    soup = make_soup(html)
    results: list[dict[str, str]] = []
    for block in soup.select("div.result"):
        anchor = block.select_one("a.result__a")
        if not anchor:
            continue
        href = _attr_text(anchor, "href")
        url = absolute_url(_decode_ddg_redirect(href), base="https://duckduckgo.com/")
        if not url:
            continue
        title = _clean_result_text(anchor.get_text(" ", strip=True))
        snippet_tag = block.select_one(".result__snippet")
        snippet = _clean_result_text(snippet_tag.get_text(" ", strip=True)) if snippet_tag else ""
        results.append({"title": title, "url": url, "snippet": snippet, "source": "duckduckgo"})
        if len(results) >= limit:
            break
    return results


def _decode_bing_redirect(href: str) -> str:
    """Unwrap Bing's ``/ck/a?...&u=a1<base64url>`` redirect wrapper."""

    if not href:
        return href
    parts = urllib.parse.urlsplit(href)
    if "bing.com" not in parts.netloc.lower() or not parts.path.startswith("/ck/"):
        return href
    query = urllib.parse.parse_qs(parts.query)
    value = (query.get("u") or [""])[0]
    if not value.startswith("a1"):
        return href
    payload = value[2:]
    payload += "=" * (-len(payload) % 4)
    try:
        decoded = base64.urlsafe_b64decode(payload.encode("ascii")).decode("utf-8", "ignore")
    except Exception:
        return href
    return decoded if decoded.startswith(("http://", "https://")) else href


def _decode_ddg_redirect(href: str) -> str:
    if not href:
        return href
    parts = urllib.parse.urlsplit(href)
    if "duckduckgo.com" not in parts.netloc.lower():
        return href
    query = urllib.parse.parse_qs(parts.query)
    value = (query.get("uddg") or [""])[0]
    return urllib.parse.unquote(value) if value else href


# ---------------------------------------------------------------------------
# HTML inspection
# ---------------------------------------------------------------------------

_SKIP_TAGS = {
    "script",
    "style",
    "noscript",
    "template",
    "svg",
    "canvas",
    "iframe",
    "form",
    "button",
    "input",
    "select",
    "textarea",
    "nav",
    "footer",
    "aside",
    "header",
}

_DYNAMIC_MARKERS = (
    "__NEXT_DATA__",
    "__NUXT__",
    'id="root"',
    "id='root'",
    'id="app"',
    "id='app'",
    "window.__INITIAL_STATE__",
    "data-reactroot",
)


def make_soup(html: str) -> BeautifulSoup:
    try:
        return BeautifulSoup(html or "", "lxml")
    except Exception:
        return BeautifulSoup(html or "", "html.parser")


def visible_text(html: str) -> str:
    soup = make_soup(html)
    for tag in soup(list(_SKIP_TAGS)):
        tag.decompose()
    return re.sub(r"\s+", " ", soup.get_text(" ", strip=True)).strip()


def looks_like_html_shell(html: str) -> bool:
    """A tiny HTML document whose body is a script, cookie check or redirect.

    php.cn and similar sites answer a plain HTTP request with a few dozen bytes
    that only a browser can resolve; without this, extraction reports an empty
    page even though the rendered page is readable.
    """

    if not html or len(html) > 4000:
        return False
    if len(visible_text(html)) >= 120:
        return False
    lowered = html.lower()
    return "<script" in lowered or "location" in lowered or "window." in lowered


def looks_dynamic(html: str) -> bool:
    """Heuristic: a short visible body plus SPA markers suggests JS rendering."""

    if not html:
        return False
    head = html.lstrip()[:1000].lower()
    if head.startswith("<?xml") or head.startswith("<rss") or head.startswith("<feed"):
        return False
    script_count = html.lower().count("<script")
    marker_hit = any(marker in html for marker in _DYNAMIC_MARKERS)
    text = visible_text(html)
    if len(text) < 400:
        return marker_hit or script_count >= 3
    return False


# ---------------------------------------------------------------------------
# Markdown conversion
# ---------------------------------------------------------------------------

_INLINE_WS_RE = re.compile(r"[ \t\r\f\v]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")


def _normalize_markdown(markdown: str) -> str:
    text = (markdown or "").replace("\r\n", "\n").replace("\r", "\n")
    text = _MULTI_NEWLINE_RE.sub("\n\n", text)
    return text.strip()


def _hard_split_block(block: str, size: int) -> list[str]:
    pieces: list[str] = []
    remaining = block.strip()
    while len(remaining) > size:
        cut = remaining.rfind("\n", 0, size)
        if cut < size // 2:
            for marker in ("。", "！", "？", ". ", "! ", "? "):
                candidate = remaining.rfind(marker, 0, size)
                if candidate >= size // 2:
                    cut = candidate + len(marker)
                    break
        if cut < size // 2:
            cut = remaining.rfind(" ", 0, size)
        if cut < size // 2:
            cut = size
        pieces.append(remaining[:cut].strip())
        remaining = remaining[cut:].strip()
    if remaining:
        pieces.append(remaining)
    return [piece for piece in pieces if piece]


def chunk_markdown(markdown: str, size: int = 4000, overlap: int = 0) -> list[dict[str, Any]]:
    """Split Markdown into context-sized chunks at paragraph boundaries.

    Each chunk records the nearest preceding heading so an agent can tell
    which section it is reading without re-reading the whole document.
    """

    if size <= 0:
        return []
    text = _normalize_markdown(markdown)
    if not text:
        return []
    blocks = re.split(r"\n{2,}", text)
    chunks: list[dict[str, Any]] = []
    current: list[str] = []
    current_len = 0
    heading = ""
    overlap = max(0, min(overlap, size // 2))

    def flush() -> None:
        nonlocal current, current_len
        body = "\n\n".join(current).strip()
        if body:
            chunks.append(
                {
                    "index": len(chunks) + 1,
                    "heading": heading,
                    "chars": len(body),
                    "text": body,
                }
            )
        current = []
        current_len = 0

    for block in blocks:
        block = block.strip()
        if not block:
            continue
        match = re.match(r"^(#{1,6})\s+(.+)$", block)
        if match and len(block) < 300:
            heading = match.group(2).strip()
        pieces = _hard_split_block(block, size) if len(block) > size else [block]
        for piece in pieces:
            if current and current_len + len(piece) + 2 > size:
                flush()
                if overlap and chunks:
                    tail = chunks[-1]["text"][-overlap:]
                    current = [tail]
                    current_len = len(tail)
            current.append(piece)
            current_len += len(piece) + 2
    flush()
    return chunks


def html_to_markdown(
    html: str,
    url: Optional[str] = None,
    *,
    include_tables: bool = True,
    keep_links: bool = False,
    include_images: bool = False,
) -> str:
    """Convert HTML to clean Markdown, preferring trafilatura when available."""

    markdown = _trafilatura_markdown(
        html,
        url=url,
        include_tables=include_tables,
        keep_links=keep_links,
        include_images=include_images,
    )
    if markdown and markdown.strip():
        return _normalize_markdown(markdown)

    return _bs4_to_markdown(
        html,
        url=url,
        include_tables=include_tables,
        keep_links=keep_links,
        include_images=include_images,
    )


def _trafilatura_markdown(
    html: str,
    *,
    url: Optional[str],
    include_tables: bool,
    keep_links: bool,
    include_images: bool,
) -> str:
    try:
        import trafilatura  # type: ignore
    except ImportError:
        return ""
    try:
        return trafilatura.extract(
            html,
            url=url,
            output_format="markdown",
            include_tables=include_tables,
            include_links=keep_links,
            include_images=include_images,
            include_comments=False,
            include_formatting=True,
            favor_recall=True,
            # A global deduplication cache would silently drop sentences seen in
            # an earlier page during a long agent session. Duplicate removal
            # inside one document is already handled by trafilatura itself.
            deduplicate=False,
        ) or ""
    except Exception:
        return ""


@dataclass
class _RenderContext:
    url: Optional[str]
    include_tables: bool
    keep_links: bool
    include_images: bool


def _bs4_to_markdown(
    html: str,
    url: Optional[str],
    *,
    include_tables: bool,
    keep_links: bool,
    include_images: bool,
) -> str:
    """A dependency-light fallback converter used when trafilatura is absent."""

    soup = make_soup(html)
    for tag in soup(list(_SKIP_TAGS)):
        tag.decompose()
    for tag in soup.find_all(attrs={"role": ["navigation", "banner", "contentinfo", "complementary"]}):
        tag.decompose()

    root: Tag = soup.find("article") or soup.find("main") or soup.body or soup  # type: ignore[assignment]
    ctx = _RenderContext(
        url=url,
        include_tables=include_tables,
        keep_links=keep_links,
        include_images=include_images,
    )
    text = _render_children(root, ctx)
    return _normalize_markdown(text)


def _render_children(node: Tag, ctx: _RenderContext) -> str:
    return "".join(_render_node(child, ctx) for child in node.children)


def _render_node(node: Any, ctx: _RenderContext) -> str:
    if isinstance(node, NavigableString):
        text = str(node)
        if not text.strip():
            return "" if "\n" in text else " "
        return _INLINE_WS_RE.sub(" ", text)

    if not isinstance(node, Tag):
        return ""

    name = (node.name or "").lower()
    if name in _SKIP_TAGS:
        return ""
    if name in ("h1", "h2", "h3", "h4", "h5", "h6"):
        heading = _inline(node, ctx).strip()
        if not heading:
            return ""
        return f"\n\n{'#' * int(name[1])} {heading}\n\n"
    if name == "p":
        paragraph = _inline(node, ctx).strip()
        return f"\n\n{paragraph}\n\n" if paragraph else ""
    if name == "br":
        return "  \n"
    if name == "hr":
        return "\n\n---\n\n"
    if name in ("ul", "ol"):
        listing = _render_list(node, ctx)
        return f"\n\n{listing}\n\n" if listing else ""
    if name == "pre":
        code = node.get_text().strip("\n")
        if not code.strip():
            return ""
        return f"\n\n```\n{code}\n```\n\n"
    if name == "blockquote":
        body = _render_children(node, ctx).strip()
        if not body:
            return ""
        quoted = "\n".join(f"> {line}" if line else ">" for line in body.split("\n"))
        return f"\n\n{quoted}\n\n"
    if name == "table":
        if ctx.include_tables:
            table_md = _table_markdown(node)
            if table_md:
                return f"\n\n{table_md}\n\n"
        return f"\n\n{_render_children(node, ctx).strip()}\n\n"
    if name == "img":
        if not ctx.include_images:
            return ""
        src = absolute_url(_attr_text(node, "src"), ctx.url)
        if not src:
            return ""
        alt = _clean_result_text(_attr_text(node, "alt"))
        return f"![{alt}]({src})"
    if name == "a":
        return _inline(node, ctx)
    if name == "code":
        code = node.get_text().strip("\n")
        return f"`{code}`" if code else ""
    if name in ("strong", "b"):
        inner = _inline(node, ctx).strip()
        return f"**{inner}**" if inner else ""
    if name in ("em", "i"):
        inner = _inline(node, ctx).strip()
        return f"*{inner}*" if inner else ""
    return _render_children(node, ctx)


def _inline(node: Tag, ctx: _RenderContext) -> str:
    parts: list[str] = []
    for child in node.children:
        if isinstance(child, NavigableString):
            parts.append(_INLINE_WS_RE.sub(" ", str(child)))
            continue
        if not isinstance(child, Tag):
            continue
        name = (child.name or "").lower()
        if name in _SKIP_TAGS:
            continue
        if name == "br":
            parts.append(" ")
        elif name == "a":
            label = _clean_result_text(child.get_text(" ", strip=True))
            href = absolute_url(_attr_text(child, "href"), ctx.url)
            if ctx.keep_links and href and label:
                parts.append(f"[{label}]({href})")
            else:
                parts.append(label)
        elif name in ("strong", "b"):
            inner = _inline(child, ctx).strip()
            if inner:
                parts.append(f"**{inner}**")
        elif name in ("em", "i"):
            inner = _inline(child, ctx).strip()
            if inner:
                parts.append(f"*{inner}*")
        elif name == "code":
            code = child.get_text().strip("\n")
            if code:
                parts.append(f"`{code}`")
        elif name == "img":
            if ctx.include_images:
                src = absolute_url(_attr_text(child, "src"), ctx.url)
                if src:
                    parts.append(f"![{_clean_result_text(_attr_text(child, 'alt'))}]({src})")
        else:
            parts.append(_inline(child, ctx))
    text = "".join(parts)
    return re.sub(r"[ \t]{2,}", " ", text)


def _render_list(node: Tag, ctx: _RenderContext) -> str:
    ordered = (node.name or "").lower() == "ol"
    try:
        index = _int_attr(node, "start", 1)
    except (TypeError, ValueError):
        index = 1

    lines: list[str] = []
    for item in node.find_all("li", recursive=False):
        body = _render_children(item, ctx).strip()
        body = re.sub(r"\n{2,}", "\n", body)
        body = body.replace("\n", "\n  ")
        marker = f"{index}." if ordered else "-"
        lines.append(f"{marker} {body}".rstrip())
        index += 1
    return "\n".join(lines)


def _escape_table_cell(value: str) -> str:
    return value.replace("|", r"\|").replace("\n", " ").strip()


def _table_markdown(table: Tag) -> str:
    rows: list[list[str]] = []
    for tr in table.find_all("tr"):
        # Skip rows that belong to a nested table.
        if tr.find_parent("table") is not table:
            continue
        cells: list[str] = []
        for cell in tr.find_all(["th", "td"]):
            if cell.find_parent("tr") is not tr:
                continue
            cells.append(_clean_result_text(cell.get_text(" ", strip=True)))
        if cells:
            rows.append(cells)

    if len(rows) < 2:
        return ""
    width = max(len(row) for row in rows)
    if width < 2:
        return ""
    rows = [row + [""] * (width - len(row)) for row in rows]

    header = rows[0]
    body = rows[1:]
    lines = [
        "| " + " | ".join(_escape_table_cell(cell) for cell in header) + " |",
        "| " + " | ".join("---" for _ in range(width)) + " |",
    ]
    for row in body:
        lines.append("| " + " | ".join(_escape_table_cell(cell) for cell in row) + " |")
    return "\n".join(lines)


def extract_tables(html: str, *, max_tables: int = 20, max_columns: int = 40) -> list[dict[str, Any]]:
    """Extract data tables from HTML as structured rows plus Markdown."""

    soup = make_soup(html)
    tables: list[dict[str, Any]] = []
    for table in soup.find_all("table"):
        caption_tag = table.find("caption")
        caption = _clean_result_text(caption_tag.get_text(" ", strip=True)) if caption_tag else ""
        rows: list[list[str]] = []
        for tr in table.find_all("tr"):
            if tr.find_parent("table") is not table:
                continue
            cells = [
                _clean_result_text(cell.get_text(" ", strip=True))
                for cell in tr.find_all(["th", "td"])
                if cell.find_parent("tr") is tr
            ]
            if cells:
                rows.append(cells[:max_columns])
        if len(rows) < 2:
            continue
        width = max(len(row) for row in rows)
        if width < 2:
            continue
        rows = [row + [""] * (width - len(row)) for row in rows]
        tables.append(
            {
                "caption": caption,
                "headers": rows[0],
                "rows": rows[1:],
                "markdown": _table_markdown(table),
            }
        )
        if len(tables) >= max_tables:
            break
    return tables


# ---------------------------------------------------------------------------
# Metadata extraction
# ---------------------------------------------------------------------------

_DOI_RE = re.compile(r"\b10\.\d{4,9}/[^\s\"'<>]+", re.I)
_ARXIV_RE = re.compile(r"arxiv\.org/(?:abs|pdf)/([0-9]{4}\.[0-9]{4,5}|[a-z\-]+/[0-9]{7})", re.I)

_ARTICLE_TYPES = {
    "article",
    "scholarlyarticle",
    "newsarticle",
    "blogposting",
    "techarticle",
    "report",
    "webpage",
}


def _meta_map(soup: BeautifulSoup) -> dict[str, list[str]]:
    mapping: dict[str, list[str]] = {}
    for tag in soup.find_all("meta"):
        key = tag.get("name") or tag.get("property") or tag.get("itemprop")
        value = tag.get("content")
        if key and value:
            mapping.setdefault(str(key).strip().lower(), []).append(str(value).strip())
    return mapping


def _first(mapping: dict[str, list[str]], *keys: str) -> str:
    for key in keys:
        values = mapping.get(key.lower())
        if values:
            for value in values:
                if value:
                    return value
    return ""


def _all(mapping: dict[str, list[str]], *keys: str) -> list[str]:
    values: list[str] = []
    for key in keys:
        values.extend(mapping.get(key.lower(), []))
    return [value for value in values if value]


def _iter_jsonld(soup: BeautifulSoup) -> Iterator[dict[str, Any]]:
    for tag in soup.find_all("script"):
        script_type = (tag.get("type") or "").lower()
        if "ld+json" not in script_type:
            continue
        raw = tag.string or tag.get_text()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            continue
        yield from _flatten_jsonld(data)


def _flatten_jsonld(data: Any) -> Iterator[dict[str, Any]]:
    if isinstance(data, list):
        for item in data:
            yield from _flatten_jsonld(item)
    elif isinstance(data, dict):
        if "@graph" in data:
            yield from _flatten_jsonld(data["@graph"])
        yield data


def _jsonld_article(soup: BeautifulSoup) -> dict[str, Any]:
    fallback: dict[str, Any] = {}
    for item in _iter_jsonld(soup):
        raw_type = item.get("@type")
        types = raw_type if isinstance(raw_type, list) else [raw_type]
        lowered = {str(value).lower() for value in types if value}
        if lowered & _ARTICLE_TYPES:
            return item
        if not fallback and lowered & {"organization", "website", "product"}:
            fallback = item
    return fallback


def _jsonld_names(value: Any) -> list[str]:
    if not value:
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, dict):
        name = value.get("name") or value.get("legalName")
        return [str(name).strip()] if name else []
    if isinstance(value, list):
        names: list[str] = []
        for item in value:
            names.extend(_jsonld_names(item))
        return names
    return []


def _jsonld_publisher(value: Any) -> str:
    if isinstance(value, dict):
        name = value.get("name")
        if name:
            return str(name).strip()
        parent = value.get("parentOrganization")
        return _jsonld_publisher(parent) if parent else ""
    if isinstance(value, list) and value:
        return _jsonld_publisher(value[0])
    if isinstance(value, str):
        return value.strip()
    return ""


def _clean_doi(value: str) -> str:
    return value.rstrip(".,;:)]}。，；").strip()


def extract_metadata(html: str, url: Optional[str] = None) -> dict[str, Any]:
    """Extract bibliographic and social metadata without external services."""

    soup = make_soup(html)
    meta = _meta_map(soup)
    jsonld = _jsonld_article(soup)

    title = _first(meta, "citation_title", "og:title", "twitter:title", "dc.title")
    if not title:
        title_tag = soup.find("title")
        title = _clean_result_text(title_tag.get_text() if title_tag else "")
    if not title:
        title = str(jsonld.get("headline") or jsonld.get("name") or "").strip()

    authors = _all(meta, "citation_author", "dc.creator", "dcterms.creator", "author")
    if not authors:
        authors = _jsonld_names(jsonld.get("author"))

    published = _first(
        meta,
        "citation_publication_date",
        "citation_date",
        "article:published_time",
        "date",
        "dc.date",
        "dcterms.date",
    ) or str(jsonld.get("datePublished") or "").strip()

    modified = _first(meta, "article:modified_time", "og:updated_time") or str(
        jsonld.get("dateModified") or ""
    ).strip()

    journal = _first(meta, "citation_journal_title", "citation_conference_title")
    if not journal:
        journal = _jsonld_publisher(jsonld.get("isPartOf"))

    doi = _first(meta, "citation_doi", "dc.identifier", "dcterms.identifier")
    if not doi:
        candidate = ""
        if url:
            match = _DOI_RE.search(url)
            if match:
                candidate = match.group(0)
        if not candidate:
            match = _DOI_RE.search(html[:500_000])
            if match:
                candidate = match.group(0)
        doi = candidate
    doi = _clean_doi(doi)

    abstract = _first(
        meta, "citation_abstract", "dc.description", "og:description", "description", "twitter:description"
    ) or str(jsonld.get("description") or "").strip()

    keywords_raw = _all(meta, "citation_keywords", "keywords")
    jsonld_keywords = jsonld.get("keywords")
    if isinstance(jsonld_keywords, str):
        keywords_raw.append(jsonld_keywords)
    elif isinstance(jsonld_keywords, list):
        keywords_raw.extend(str(item) for item in jsonld_keywords)
    keywords: list[str] = []
    for chunk in keywords_raw:
        for word in re.split(r"[,;，；]", chunk):
            word = word.strip()
            if word and word not in keywords:
                keywords.append(word)

    canonical = ""
    for link in soup.find_all("link"):
        rel = [str(value).lower() for value in (link.attrs.get("rel") or [])]
        if "canonical" in rel and _attr_text(link, "href"):
            canonical = absolute_url(_attr_text(link, "href"), url)
            if canonical:
                break
    canonical = canonical or _first(meta, "og:url")

    language = ""
    html_tag = soup.find("html")
    if html_tag and _attr_text(html_tag, "lang"):
        language = _attr_text(html_tag, "lang")
    language = language or _first(meta, "content-language", "dc.language") or str(
        jsonld.get("inLanguage") or ""
    ).strip()

    arxiv_id = _first(meta, "citation_arxiv_id")
    if not arxiv_id:
        match = _ARXIV_RE.search(url or "") or _ARXIV_RE.search(html[:200_000])
        if match:
            arxiv_id = match.group(1)

    return {
        "title": title,
        "authors": [author for author in authors if author],
        "published": published,
        "modified": modified,
        "journal": journal,
        "volume": _first(meta, "citation_volume"),
        "issue": _first(meta, "citation_issue"),
        "first_page": _first(meta, "citation_firstpage"),
        "last_page": _first(meta, "citation_lastpage"),
        "doi": doi,
        "arxiv_id": arxiv_id,
        "abstract": abstract,
        "keywords": keywords,
        "language": language,
        "site_name": _first(meta, "og:site_name", "application-name") or str(
            jsonld.get("publisher", {}).get("name")
            if isinstance(jsonld.get("publisher"), dict)
            else ""
        ).strip(),
        "canonical_url": canonical,
        "og_type": _first(meta, "og:type"),
    }


# ---------------------------------------------------------------------------
# Optional dynamic rendering
# ---------------------------------------------------------------------------


def _render_proxy_cli() -> Path:
    return Path(__file__).resolve().parent.parent / "browser" / "lib" / "pinning-proxy-cli.js"


def _start_render_proxy(config: FetchConfig) -> tuple[Any, int, str]:
    """Start the Node pinning proxy used by the Python render path."""

    _assert_strict_isolation_allows_private(config.allow_private)
    node = shutil.which("node")
    if not node:
        raise RenderUnavailable(
            "pinned dynamic rendering needs Node.js 18+ and the bundled "
            "pinning proxy; install Node or use browser mode (page-read)"
        )
    cli = _render_proxy_cli()
    if not cli.exists():
        raise RenderUnavailable(f"the render proxy is missing: {cli}")
    token = secrets.token_hex(16)
    env = dict(os.environ)
    env["WEB_FORAGER_PROXY_TOKEN"] = token
    env.pop("NODE_OPTIONS", None)
    env.pop("NODE_PATH", None)
    if config.allow_private:
        env["WEB_FORAGER_ALLOW_PRIVATE"] = "1"
    else:
        env.pop("WEB_FORAGER_ALLOW_PRIVATE", None)
    process = subprocess.Popen(
        [node, str(cli)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        env=env,
        close_fds=True,
    )
    box: dict[str, Any] = {}

    def read_line() -> None:
        try:
            box["line"] = process.stdout.readline() if process.stdout else ""
        except Exception:
            box["line"] = ""

    reader = threading.Thread(target=read_line, daemon=True)
    reader.start()
    reader.join(10.0)
    line = str(box.get("line") or "").strip()
    if not line:
        _stop_render_proxy(process)
        raise RenderUnavailable("the render pinning proxy did not start")
    try:
        info = json.loads(line)
        port = int(info["port"])
        if info.get("token") != token or not 0 < port < 65536:
            raise ValueError("handshake mismatch")
    except Exception as exc:
        _stop_render_proxy(process)
        raise RenderUnavailable("the render pinning proxy returned an invalid handshake") from exc
    return process, port, token


def _stop_render_proxy(process: Any) -> None:
    if process is None:
        return
    for stream in (process.stdin, process.stdout, process.stderr):
        try:
            if stream:
                stream.close()
        except Exception:
            pass
    try:
        process.terminate()
    except Exception:
        pass
    try:
        process.wait(timeout=5)
    except Exception:
        try:
            process.kill()
        except Exception:
            pass


_RENDER_ALLOWED_METHOD_DEFAULTS = frozenset({"GET", "HEAD"})
_RENDER_OPTIONAL_METHODS = frozenset(
    {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}
)
_RENDER_DEFAULT_MAX_REQUEST_BYTES = 1024 * 1024


def _render_allowed_methods() -> frozenset[str] | None:
    raw = os.environ.get("WEB_FORAGER_BROWSER_ALLOW_METHODS", "").strip()
    if not raw:
        return _RENDER_ALLOWED_METHOD_DEFAULTS
    tokens = [item.strip().upper() for item in raw.split(",") if item.strip()]
    if not tokens:
        return None
    methods = set(_RENDER_ALLOWED_METHOD_DEFAULTS)
    for token in tokens:
        if token not in _RENDER_OPTIONAL_METHODS:
            return None
        methods.add(token)
    return frozenset(methods)


def _render_max_request_bytes() -> int | None:
    raw = os.environ.get("WEB_FORAGER_BROWSER_MAX_REQUEST_BYTES", "").strip()
    if not raw:
        return _RENDER_DEFAULT_MAX_REQUEST_BYTES
    try:
        value = float(raw)
    except ValueError:
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return max(1, int(value))


def _render_request_allowed(
    request: Any,
    allowed_methods: frozenset[str],
    max_request_bytes: int,
) -> bool:
    method = str(getattr(request, "method", "GET") or "GET").upper()
    if method not in allowed_methods:
        return False
    if method in ("GET", "HEAD"):
        return True
    headers = getattr(request, "headers", {}) or {}
    declared_raw = headers.get("content-length") or headers.get("Content-Length") or 0
    try:
        declared = int(declared_raw)
    except (TypeError, ValueError):
        return False
    if declared > max_request_bytes:
        return False
    try:
        payload = request.post_data_buffer()
    except Exception:
        payload = None
    if payload is not None and len(payload) > max_request_bytes:
        return False
    return True


def render_html(
    url: str,
    config: FetchConfig,
    robots_guard: Any = None,
) -> str:
    """Render a page with Playwright/Chromium through the pinning proxy.

    The proxy resolves and checks each HTTP/CONNECT hop and connects to that
    IP; Chromium is launched with it so a rebinding resolver cannot redirect a
    rendered page or its subresources to loopback or metadata. WebSockets are
    closed, service workers are blocked, and a navigation that robots.txt
    forbids is refused.
    """

    ensure_budget(config)
    allowed_methods = _render_allowed_methods()
    max_request_bytes = _render_max_request_bytes()
    if allowed_methods is None:
        raise RenderUnavailable(
            "WEB_FORAGER_BROWSER_ALLOW_METHODS must be a comma-separated list "
            "of known HTTP methods"
        )
    if max_request_bytes is None:
        raise RenderUnavailable(
            "WEB_FORAGER_BROWSER_MAX_REQUEST_BYTES must be a positive number "
            "of bytes"
        )
    assert_public_url(url, allow_private=config.allow_private)
    if robots_guard is not None:
        robots_guard(url)
    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except ImportError as exc:
        raise RenderUnavailable(
            "Playwright is not installed; dynamic rendering is disabled. "
            "Enable it with: pip install playwright && playwright install chromium"
        ) from exc
    except Exception as exc:
        raise RenderUnavailable(
            f"Playwright could not be imported ({exc}). Reinstall it with: "
            "pip install playwright && playwright install chromium"
        ) from exc

    left = remaining_budget(config)
    timeout_ms = max(5_000, int(config.timeout * 1000))
    if left != float("inf"):
        timeout_ms = max(2_000, min(timeout_ms, int(left * 1000)))
    proxy_process: Any = None
    try:
        proxy_process, proxy_port, proxy_token = _start_render_proxy(config)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                headless=True,
                proxy={
                    "server": f"http://127.0.0.1:{proxy_port}",
                    "username": "wf",
                    "password": proxy_token,
                },
                args=[
                    "--proxy-bypass-list=<-loopback>",
                    "--disable-quic",
                    "--disable-webtransport",
                    "--disable-features=WebTransport",
                    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                ],
            )
            try:
                context = browser.new_context(
                    user_agent=config.user_agent,
                    service_workers="block",
                )
                try:
                    context.route_web_socket("**/*", lambda socket: socket.close())
                except AttributeError as exc:
                    raise RenderUnavailable(
                        "Playwright 1.48+ is required for WebSocket isolation "
                        "in rendering"
                    ) from exc

                denied: list[str] = []

                def guard_request(route: Any) -> None:
                    """Block private/file subresources, not just the document.

                    ``page.goto`` checks the requested and final document URL,
                    but a hostile page can still ask Chromium to load an image,
                    script or fetch() from 127.0.0.1, the LAN or a metadata
                    endpoint. The browser-mode bridge already installs this
                    filter; the Python render path needs the same boundary.
                    """

                    request_url = route.request.url
                    if request_url.startswith(("file:", "filesystem:")):
                        route.abort()
                        return
                    if request_url.startswith(("http://", "https://")):
                        try:
                            assert_public_url(
                                request_url, allow_private=config.allow_private
                            )
                            if (
                                robots_guard is not None
                                and route.request.is_navigation_request()
                            ):
                                robots_guard(request_url)
                        except UnsafeAddress:
                            route.abort()
                            return
                        except RobotsDenied:
                            denied.append(request_url)
                            route.abort()
                            return
                        if not _render_request_allowed(
                            route.request, allowed_methods, max_request_bytes
                        ):
                            route.abort()
                            return
                    route.continue_()

                context.route("**/*", guard_request)
                page = context.new_page()
                page.set_default_timeout(timeout_ms)
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                except Exception:
                    if denied:
                        raise RobotsDenied(
                            f"robots.txt disallows rendering {denied[0]}"
                        )
                    raise
                if denied:
                    raise RobotsDenied(
                        f"robots.txt disallows rendering {denied[0]}"
                    )
                # A JS or meta redirect can land on a private or disallowed
                # address; check where the document actually ended up.
                assert_public_url(page.url, allow_private=config.allow_private)
                if robots_guard is not None:
                    robots_guard(page.url)
                try:
                    page.wait_for_load_state("networkidle", timeout=min(5_000, timeout_ms))
                except Exception:
                    pass
                if config.wait_for:
                    try:
                        page.wait_for_selector(config.wait_for, timeout=min(10_000, timeout_ms))
                    except Exception:
                        pass
                for _ in range(config.scroll):
                    try:
                        page.mouse.wheel(0, 1800)
                        page.wait_for_timeout(350)
                    except Exception:
                        break
                page.wait_for_timeout(500)
                html = page.content()
                context.close()
                return html
            finally:
                browser.close()
    except RenderUnavailable:
        raise
    except Exception as exc:
        raise RenderUnavailable(f"Playwright rendering failed: {exc}") from exc
    finally:
        _stop_render_proxy(proxy_process)


# ---------------------------------------------------------------------------
# Link discovery, sessions and agentic browsing
# ---------------------------------------------------------------------------

_SKIP_LINK_WORDS = (
    "登录",
    "注册",
    "隐私",
    "免责声明",
    "广告",
    "login",
    "sign in",
    "sign up",
    "register",
    "privacy",
    "cookie",
)
_SKIP_LINK_EXTENSIONS = (".zip", ".rar", ".7z", ".exe", ".dmg", ".apk", ".mp4", ".mp3", ".iso")


def _link_in_skipped_region(anchor: Tag) -> bool:
    """True for chrome (nav, forms, page header) but not an article's header.

    A results page commonly wraps each card's title in ``<article><header>``;
    skipping every ``<header>`` silently dropped the very links a caller wants.
    """

    inside_content = anchor.find_parent(["article", "main"]) is not None
    for parent in anchor.parents:
        name = parent.name
        if name not in _SKIP_TAGS:
            continue
        if name == "header" and inside_content:
            continue
        return True
    return False


def extract_links(
    html: str,
    base_url: str,
    query: str = "",
    limit: int = 20,
    same_site: bool = True,
) -> list[dict[str, Any]]:
    """Rank in-page links for a follow-up visit.

    Ordering follows the query: anchor text that covers more query tokens
    ranks first; ties keep document order (how a human scans a page).
    """

    soup = make_soup(html)
    base_host = urllib.parse.urlsplit(base_url).netloc.lower()
    tokens = _query_tokens(query)
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    order = 0

    for anchor in soup.find_all("a", href=True):
        if _link_in_skipped_region(anchor):
            continue
        url = absolute_url(_attr_text(anchor, "href"), base_url)
        if not url or url in seen:
            continue
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in _ALLOWED_SCHEMES:
            continue
        if same_site and parts.netloc.lower() != base_host:
            continue
        text = _clean_result_text(anchor.get_text(" ", strip=True))
        if len(text) < 3:
            continue
        lowered = text.lower()
        if any(word in lowered for word in _SKIP_LINK_WORDS):
            continue
        if any(parts.path.lower().endswith(ext) for ext in _SKIP_LINK_EXTENSIONS):
            continue
        score = result_coverage({"title": text, "snippet": "", "url": url}, tokens)
        candidates.append(
            {"url": url, "text": text, "score": round(score, 3), "order": order}
        )
        seen.add(url)
        order += 1

    candidates.sort(key=lambda item: (-item["score"], item["order"]))
    return candidates[:limit]


def session_path(name: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", str(name or "")).strip("-._") or "default"
    return Path.home() / ".web-forager" / "sessions" / f"{safe}.json"


def load_session(name: str) -> dict[str, Any]:
    path = session_path(name)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("visited", [])
    data.setdefault("trail", [])
    return data


def save_session(name: str, data: dict[str, Any]) -> Path:
    path = session_path(name)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    _private_path(path.parent, 0o700)
    payload = {
        "visited": list(data.get("visited", []))[-1000:],
        "trail": list(data.get("trail", []))[-500:],
        "updated_at": utc_now(),
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _private_path(path, 0o600)
    return path


def _session_entry_allowed(entry: Any, gate: str) -> bool:
    """False when a session entry would be withheld by the current gate."""

    texts: list[str] = []
    if isinstance(entry, str):
        texts = [entry]
    elif isinstance(entry, dict):
        texts = [
            str(value)
            for key, value in entry.items()
            if isinstance(value, str) and key in ("url", "from", "title", "error")
        ]
    fields = {f"f{index}": text for index, text in enumerate(texts) if text.strip()}
    if not fields:
        return True
    return not untrusted.screen(fields, gate=gate)["withhold"]


def surf_web(
    seed: str,
    config: Optional[FetchConfig] = None,
    depth: int = 1,
    follow: Optional[str] = None,
    max_pages: Optional[int] = None,
    engine_name: str = "auto",
    session: Optional[str] = None,
    fetcher: Optional[HttpFetcher] = None,
) -> dict[str, Any]:
    """Search or open a page, then follow ranked links like a human browsing.

    ``--session`` makes the walk resumable: visited URLs are skipped on the
    next run and the trail is appended to ``~/.web-forager/sessions/<name>.json``.
    """

    config = config or FetchConfig()
    config.validate()
    follow = follow or config.follow
    if follow not in ("same-site", "all", "none"):
        raise ValueError("follow must be same-site, all or none")
    config.follow = follow
    config.extract_links = True
    max_pages = max_pages or config.max_pages

    own_fetcher = fetcher is None
    fetcher = fetcher or HttpFetcher(config)
    session_data = load_session(session) if session else {"visited": [], "trail": []}
    visited: set[str] = set(session_data.get("visited", []))
    trail: list[dict[str, Any]] = list(session_data.get("trail", []))
    pages: list[dict[str, Any]] = []
    search_results: list[dict[str, str]] = []
    render_fallbacks = 0

    seed_text = str(seed or "").strip()
    if not seed_text:
        raise ValueError("surf needs a URL or a search query")
    is_url = seed_text.lower().startswith(("http://", "https://"))
    query = "" if is_url else seed_text

    try:
        if is_url:
            seeds = [normalize_url(seed_text)]
        else:
            search_results = search(
                query, config, engine=engine_name, limit=config.num_results, fetcher=fetcher
            )
            seeds = [item["url"] for item in search_results[:max_pages]]

        queue: list[tuple[str, str, int]] = [(url, "search" if not is_url else "seed", 0) for url in seeds]

        while queue and len(pages) < max_pages:
            url, origin, level = queue.pop(0)
            if url in visited:
                continue
            visited.add(url)
            try:
                page = fetch_page(
                    url,
                    config,
                    fetcher=fetcher,
                    query=query,
                    allow_render_fallback=(
                        config.render == "auto" and render_fallbacks < 2
                    ),
                )
                if page.get("render_fallback"):
                    render_fallbacks += 1
            except (
                RobotsDenied,
                FetchError,
                ExtractionError,
                RenderUnavailable,
                PdfUnavailable,
                PdfExtractionError,
            ) as exc:
                pages.append({"url": url, "error": f"{exc.__class__.__name__}: {exc}"})
                trail.append(
                    {
                        "step": len(trail) + 1,
                        "level": level,
                        "from": origin,
                        "url": url,
                        "error": f"{exc.__class__.__name__}: {exc}",
                    }
                )
                continue

            pages.append(page)
            trail.append(
                {
                    "step": len(trail) + 1,
                    "level": level,
                    "from": origin,
                    "url": url,
                    "title": page.get("title", ""),
                }
            )

            if level < depth and follow != "none":
                for link in page.get("links", [])[: config.max_links]:
                    if link["url"] in visited:
                        continue
                    queue.append((link["url"], url, level + 1))

        return {
            "mode": "surf",
            "seed": seed_text,
            "query": query,
            "engine": engine_name,
            "depth": depth,
            "follow": follow,
            "session": session or "",
            "search_results": search_results,
            "trail": trail,
            "visited": sorted(visited),
            "pages": pages,
        }
    finally:
        if session:
            # The session file is a delivery path of its own: dropping the
            # strings from the returned payload does not clean the copy on
            # disk.  Remove entries the gate would withhold before saving.
            gate = config.input_gate
            visited_saved = sorted(visited)
            trail_saved = list(trail)
            if gate != "off":
                visited_saved = [
                    url for url in visited_saved if _session_entry_allowed(url, gate)
                ]
                trail_saved = [
                    entry for entry in trail_saved if _session_entry_allowed(entry, gate)
                ]
            save_session(session, {"visited": visited_saved, "trail": trail_saved})
        if own_fetcher:
            fetcher.close()


# ---------------------------------------------------------------------------
# High-level pipeline
# ---------------------------------------------------------------------------


# Interstitials served instead of content. They are checked only when the
# extracted body is short, so an article *about* verification is not flagged.
_VERIFICATION_PATTERNS = (
    "verify you are human",
    "unusual traffic",
    "enable javascript and cookies to continue",
    "complete the security check",
)
_WECHAT_VERIFICATION_PATTERNS = (
    "环境异常",
    "完成验证后即可继续访问",
    "请在微信客户端打开链接",
    "访问过于频繁",
)
_BILIBILI_VERIFICATION_PATTERNS = (
    "验证码_哔哩哔哩",
    "请输入验证码",
    "滑动验证",
    "安全验证",
    "访问异常",
    "请求过于频繁",
)
_VERIFICATION_MAX_CHARS = 1500


def looks_like_verification_page(markdown: str, title: str, url: str) -> str:
    """Return the marker that identifies a verification page, or ``""``.

    WeChat is checked by host because its interstitial is served on the article
    URL itself; the generic English markers are safe anywhere as long as the
    page carries almost no content.  The caller turns a match into
    ``VerificationRequired`` so a record says what happened instead of handing
    back 65 characters of an error page as if it were the article.
    """

    text = f"{title}\n{markdown}".strip()
    if not text or len(text) > _VERIFICATION_MAX_CHARS:
        return ""
    lowered = text.lower()
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    if host == "mp.weixin.qq.com" or host.endswith(".weixin.qq.com"):
        for marker in _WECHAT_VERIFICATION_PATTERNS:
            if marker.lower() in lowered:
                return marker
    if host == "bilibili.com" or host.endswith(".bilibili.com") or host == "b23.tv":
        for marker in _BILIBILI_VERIFICATION_PATTERNS:
            if marker in text:
                return marker
    for marker in _VERIFICATION_PATTERNS:
        if marker in lowered:
            return marker
    return ""


def _initial_security(gate: str) -> dict[str, Any]:
    """The security block before (or without) a scan.

    A skipped scan is inconclusive, never ``allow``: ``allow`` is reserved for
    a clean, complete scan.  A record whose gate is off therefore carries this
    block unchanged and a warning saying so.
    """

    return {
        "trust": "untrusted",
        "scan_status": "skipped",
        "gate": gate,
        "disposition": "inconclusive",
        "risk_score": 0,
        "risk_level": "none",
        "findings": [],
        "coverage": {},
        "provenance": {},
        "rule_catalog": untrusted.CATALOG_DIGEST,
    }


_MAX_STYLESHEETS = 3
_MAX_STYLESHEET_IMPORTS = 2
_MAX_STYLESHEET_BYTES = 256_000
_IMPORT_RE = re.compile(
    r"@import\s+(?:url\(\s*)?['\"]?([^'\")\s;]+)", re.I
)


def _same_origin_stylesheets(html: str, base_url: str) -> list[str]:
    soup = make_soup(html)
    origin = origin_of(base_url)
    urls: list[str] = []
    for link in soup.find_all("link"):
        rel = {str(item).lower() for item in (link.get("rel") or [])}
        if "stylesheet" not in rel:
            continue
        href = str(link.get("href") or "").strip()
        if not href:
            continue
        try:
            candidate = normalize_url(urllib.parse.urljoin(base_url, href))
        except Exception:
            continue
        if origin_of(candidate) == origin:
            urls.append(candidate)
    return urls


def _inline_imports(html: str, base_url: str) -> list[str]:
    soup = make_soup(html)
    origin = origin_of(base_url)
    urls: list[str] = []
    for style in soup.find_all("style"):
        css = style.string if style.string is not None else style.get_text()
        for target in _IMPORT_RE.findall(css or ""):
            try:
                candidate = normalize_url(urllib.parse.urljoin(base_url, target))
            except Exception:
                continue
            if origin_of(candidate) == origin:
                urls.append(candidate)
    return urls


def fetch_stylesheets(
    html: str,
    base_url: str,
    config: FetchConfig,
    fetcher: Optional[HttpFetcher] = None,
) -> tuple[str, dict[str, int]]:
    """Read same-origin stylesheets so the hidden-CSS layer can be checked.

    Cross-origin stylesheets (CDNs, font services) are deliberately not
    fetched: that would turn a page read into third-party requests the caller
    did not ask for.  They stay in ``external_stylesheets`` and keep the layer
    incomplete, which is what ``paranoid`` acts on.
    """

    stats = {"fetched": 0, "failed": 0, "imports_fetched": 0, "imports_failed": 0}
    if (
        not html
        or fetcher is None
        or not config.fetch_stylesheets
        or config.input_gate not in ("strict", "paranoid")
    ):
        return "", stats

    origin = origin_of(base_url)
    texts: list[str] = []

    def pull(target: str) -> str:
        # A stylesheet is a target page, not a query endpoint: it always uses
        # `respect` even when the operator set `warn` for the page.  Reading a
        # disallowed sheet would be an override this record does not carry;
        # denying it keeps the layer honestly incomplete instead.
        stylesheet = fetcher.fetch(target, robots_policy="respect")
        if stylesheet.status != 200:
            raise FetchError(
                f"HTTP {stylesheet.status} for stylesheet {target}",
                status=stylesheet.status,
            )
        text = stylesheet.text or ""
        if len(text) > _MAX_STYLESHEET_BYTES:
            raise FetchError(f"stylesheet too large: {target}")
        return text

    for url in _same_origin_stylesheets(html, base_url)[: _MAX_STYLESHEETS]:
        try:
            text = pull(url)
        except BudgetExceeded:
            stats["failed"] += 1
            break
        except Exception:
            stats["failed"] += 1
            continue
        texts.append(text)
        stats["fetched"] += 1
        for target in _IMPORT_RE.findall(text):
            if stats["imports_fetched"] >= _MAX_STYLESHEET_IMPORTS:
                stats["imports_failed"] += 1
                continue
            try:
                imported = normalize_url(urllib.parse.urljoin(url, target))
            except Exception:
                stats["imports_failed"] += 1
                continue
            if origin_of(imported) != origin:
                stats["imports_failed"] += 1
                continue
            try:
                imported_text = pull(imported)
            except Exception:
                stats["imports_failed"] += 1
                continue
            texts.append(imported_text)
            stats["imports_fetched"] += 1

    for target in _inline_imports(html, base_url):
        if stats["imports_fetched"] >= _MAX_STYLESHEET_IMPORTS:
            stats["imports_failed"] += 1
            continue
        try:
            imported_text = pull(target)
        except Exception:
            stats["imports_failed"] += 1
            continue
        texts.append(imported_text)
        stats["imports_fetched"] += 1

    return "\n".join(texts), stats


def fetch_page(
    url: str,
    config: Optional[FetchConfig] = None,
    fetcher: Optional[HttpFetcher] = None,
    query: str = "",
    allow_render_fallback: bool = True,
) -> dict[str, Any]:
    """Fetch one URL and return a JSON-serialisable record."""

    config = config or FetchConfig()
    config.validate()
    url = normalize_url(url)
    own_fetcher = fetcher is None
    fetcher = fetcher or HttpFetcher(config)
    warnings: list[str] = []

    try:
        response: Optional[HttpResponse] = None
        policy = fetcher.assert_allowed(url)
        robots_checked = bool(config.respect_robots and config.robots_policy != "ignore")
        robots_overridden = bool(robots_checked and not policy.allowed(url))
        if robots_overridden:
            warnings.append(
                "robots.txt disallows this path; read because robots policy is "
                f"'{config.effective_robots_policy}'. This override is recorded as "
                "compliance.robots_overridden."
            )
        extra_delay = policy.crawl_delay if policy and policy.crawl_delay else 0.0

        rendered = False
        render_fallback = False
        html = ""

        if config.render == "always":
            fetcher.limiter.wait(url, extra_delay)
            html = render_html(url, config, fetcher.assert_allowed)
            rendered = True
        else:
            proxy_uses = getattr(fetcher, "proxy_uses", 0)
            response = fetcher.fetch(url)
            if getattr(fetcher, "proxy_uses", 0) > proxy_uses:
                warnings.append(
                    "this request used a proxy; the proxy resolves the target "
                    "name, so the address checked here was not pinned end to end"
                )
            if getattr(response, "robots_overridden", False) and not robots_overridden:
                robots_overridden = True
                warnings.append(
                    "a redirect target was read because robots policy is "
                    f"'{config.effective_robots_policy}'; this override is "
                    "recorded as compliance.robots_overridden."
                )
            html = response.text
            if config.render == "auto" and looks_dynamic(html):
                try:
                    rendered_html = render_html(url, config, fetcher.assert_allowed)
                    if rendered_html and len(rendered_html) > len(html):
                        html = rendered_html
                        rendered = True
                        log(f"rendered dynamically: {redact_url_for_log(url)}", config)
                except RenderUnavailable as exc:
                    warnings.append(f"dynamic rendering skipped: {exc}")
                except Exception as exc:  # pragma: no cover - defensive
                    warnings.append(f"dynamic rendering failed: {exc}")

            # Some sites answer a plain request with a 100-byte script shell
            # that only a browser resolves. It carries no SPA markers, so the
            # heuristic above misses it and extraction would report an empty
            # page. Render it once, within the caller's budget.
            if (
                allow_render_fallback
                and config.render == "auto"
                and not rendered
                and response is not None
                and "html" in response.content_type.lower()
                and looks_like_html_shell(html)
            ):
                try:
                    rendered_html = render_html(url, config, fetcher.assert_allowed)
                    if rendered_html and len(rendered_html) > len(html):
                        html = rendered_html
                        rendered = True
                        render_fallback = True
                        warnings.append(
                            "the server returned a minimal HTML shell; rendered it "
                            "once with Playwright before extraction"
                        )
                except RenderUnavailable as exc:
                    warnings.append(f"shell rendering skipped: {exc}")
                except Exception as exc:  # pragma: no cover - defensive
                    warnings.append(f"shell rendering failed: {exc}")

        content_type = response.content_type if response else "text/html"
        final_url = response.final_url if response else url
        status = response.status if response else 200

        from . import documents, feeds, pdf as pdf_mod

        is_pdf_payload = response is not None and (
            content_type in _PDF_CONTENT_TYPES or pdf_mod.is_pdf(response.content)
        )
        document_kind = ""
        feed_format = ""
        feed_hidden_seen = False
        feed_hidden_checked = True
        document_hidden = ""
        document_hidden_label = ""
        document_supplementary = ""
        document_pdf_checked = False
        document_pdf_coverage: dict[str, Any] = {}
        # HTML with hidden nodes removed; OCR reads images from this copy so a
        # hidden image cannot re-enter the record through its text.
        visible_html = ""
        stylesheet_css = ""
        stylesheet_stats = {
            "fetched": 0,
            "failed": 0,
            "imports_fetched": 0,
            "imports_failed": 0,
        }

        if is_pdf_payload and response is not None:
            try:
                pdf_document = pdf_mod.extract(response.content)
            except pdf_mod.PdfUnavailable as exc:
                raise PdfUnavailable(str(exc)) from exc
            except pdf_mod.PdfError as exc:
                raise PdfExtractionError(str(exc)) from exc
            markdown = pdf_mod.to_markdown(pdf_document, url=final_url)
            metadata = pdf_mod.to_metadata(pdf_document, url=final_url)
            tables = []
            # Invisible (3 Tr) text is reported beside the body with its own
            # provenance. pypdf's text layer may already include it, which is
            # precisely why the label matters: the record can then say that a
            # passage was never meant to be seen.
            document_hidden = str(pdf_document.get("invisible_text") or "")
            document_hidden_label = str(pdf_document.get("provenance") or "")
            document_pdf_checked = bool(pdf_document.get("invisible_checked"))
            document_pdf_coverage = dict(pdf_document.get("invisible_coverage") or {})
            warnings.append(
                f"PDF text extracted: {pdf_document.get('page_count', 0)} page(s), "
                f"{pdf_document.get('empty_pages', 0)} empty"
            )
        elif response is not None and (
            document_kind := documents.detect(response.content, content_type, final_url)
        ):
            document = documents.extract(
                response.content, document_kind, content_type, final_url
            )
            markdown = document["markdown"]
            metadata = documents.to_metadata(document, final_url)
            tables = document.get("tables") or []
            document_hidden = str(document.get("hidden_text") or "")
            document_hidden_label = str(document.get("provenance") or "")
            document_supplementary = "\n\n".join(
                str(item.get("text") or "")
                for item in document.get("supplementary") or []
            )
            warnings.append(f"{document_kind.upper()} extracted")
        elif response is not None and (
            content_type in _FEED_CONTENT_TYPES
            or (
                ("<rss" in html[:1000].lower() or "<feed" in html[:1000].lower())
                and feeds.is_feed(html)
            )
        ):
            feed = feeds.extract(html, limit=max(1, config.num_results))
            feed_format = feed["format"]
            feed_hidden_seen = bool(feed.get("hidden_html_seen"))
            feed_hidden_checked = bool(feed.get("hidden_checked", True))
            markdown = feed["markdown"]
            metadata = feeds.to_metadata(feed, final_url)
            tables = []
            warnings.append(f"feed parsed: {feed['format']} with {feed['count']} item(s)")
        elif any(ct in content_type for ct in _JSON_CONTENT_TYPES) and response is not None:
            markdown = "```json\n" + response.text.strip() + "\n```"
            metadata = {
                "title": "",
                "authors": [],
                "published": "",
                "modified": "",
                "journal": "",
                "volume": "",
                "issue": "",
                "first_page": "",
                "last_page": "",
                "doi": "",
                "arxiv_id": "",
                "abstract": "",
                "keywords": [],
                "language": "",
                "site_name": "",
                "canonical_url": "",
                "og_type": "",
            }
            tables: list[dict[str, Any]] = []
        else:
            # Hidden nodes are dropped before extraction: delivering them in
            # the Markdown body would put a whispered instruction in front of
            # the agent.  ``untrusted.hidden_html`` still counts them on the
            # original HTML, so the record says how much was excluded.
            # Same-origin stylesheets are read first when the gate is
            # fail-closed, so a `display:none` class from a linked sheet is
            # applied instead of leaving the layer unread.
            stylesheet_css, stylesheet_stats = fetch_stylesheets(
                html, final_url, config, fetcher
            )
            if stylesheet_stats["failed"] or stylesheet_stats["imports_failed"]:
                warnings.append(
                    "style layer incomplete: "
                    f"{stylesheet_stats['failed']} stylesheet(s) and "
                    f"{stylesheet_stats['imports_failed']} @import(s) were not read"
                )
            visible_html = untrusted.strip_hidden_html(
                html, extra_css=stylesheet_css
            )
            markdown = html_to_markdown(
                visible_html,
                url=final_url,
                include_tables=config.include_tables,
                keep_links=config.keep_links,
                include_images=config.include_images,
            )
            metadata = extract_metadata(html, url=final_url)
            tables = extract_tables(visible_html) if config.include_tables else []

        # OCR is opt-in twice over: the operator passes --ocr and a backend is
        # installed.  Its text is screened like any other field and is never
        # merged into the Markdown body.
        ocr_texts: list[dict[str, str]] = []
        ocr_capability: Any = False
        if (
            config.ocr
            and config.input_gate != "off"
            and not is_pdf_payload
            and not document_kind
            and not feed_format
        ):
            from . import ocr as ocr_mod

            ocr_texts, ocr_capability = ocr_mod.scan_images(
                ocr_mod.image_sources(visible_html, final_url),
                lambda target: fetcher.fetch(target, use_cache=False),
            )
            if ocr_texts:
                warnings.append(
                    f"OCR read {len(ocr_texts)} image(s); the text is screened "
                    "but not merged into the Markdown body"
                )
            elif ocr_capability == "unavailable":
                warnings.append(
                    "OCR was requested but no backend is installed "
                    "(pytesseract or rapidocr_onnxruntime)"
                )
            elif ocr_capability == "not_checked":
                warnings.append(
                    "OCR was requested but no image could be read; "
                    "coverage.ocr is not_checked and the record is partial"
                )

        marker = looks_like_verification_page(
            markdown, str(metadata.get("title", "")), final_url
        )
        if marker:
            hint = ""
            host = (urllib.parse.urlparse(final_url).hostname or "").lower()
            if host == "mp.weixin.qq.com" or host.endswith(".weixin.qq.com"):
                hint = (
                    " WeChat serves its article body only to a browser session that "
                    "has already passed verification: try the wechat-dig browser "
                    "playbook with --backend cdp and a profile you have opened once."
                )
            raise VerificationRequired(
                f"{final_url} returned a verification/anti-bot page ({marker}); "
                f"HTTP mode does not solve challenges.{hint}"
            )

        if not markdown.strip():
            raise ExtractionError(
                f"no readable content extracted from {final_url}; "
                "the page may be empty, paywalled, or require JavaScript rendering"
            )

        # Everything below came from a third party. Say so in the record, and
        # name instruction-shaped passages instead of letting them read as
        # part of the surrounding conversation.  Scan before max_chars
        # truncation: a hostile instruction near the tail of a long page must
        # not disappear just because the caller asked for a shorter body.
        injection_flags: list[str] = []
        injection_findings: list[dict[str, Any]] = []
        trust = "untrusted"
        # Links are extracted before the scan so their visible text is screened
        # with the rest of the record, not after the gate has already decided.
        links: list[dict[str, Any]] = []
        if (
            config.extract_links
            and not is_pdf_payload
            and not document_kind
            and not feed_format
        ):
            links = extract_links(
                html,
                final_url,
                query=query,
                limit=config.max_links,
                same_site=config.follow == "same-site",
            )
        audit_url = ""
        security = _initial_security(config.input_gate)
        if config.input_gate != "off":
            # Every textual field of the record is screened, not just the body:
            # a hostile <meta name="description"> or a table cell used to reach
            # the caller unchecked.
            capabilities: dict[str, Any] = {
                "unicode": True,
                "encoded": True,
                "ocr": ocr_capability,
                "semantic": False,
            }
            if not is_pdf_payload and not document_kind and not feed_format:
                # Only an HTML page has hidden nodes to strip.  A PDF, DOCX or
                # feed has no `hidden_html` layer at all, so the key is absent
                # rather than a "not checked" sentinel: absence means the layer
                # does not apply, and only a present-but-incomplete report may
                # downgrade the record to `partial`.
                capabilities["hidden_html"] = untrusted.hidden_html(
                    html,
                    markdown,
                    extra_css=stylesheet_css,
                    external_fetched=stylesheet_stats["fetched"],
                    imports_fetched=stylesheet_stats["imports_fetched"],
                )
            if document_kind in ("docx", "epub"):
                # A styles.xml (DOCX) or package CSS (EPUB) that exists but
                # cannot be read may carry a hidden run; the inherited-style
                # layer is not checked.
                capabilities["document_styles"] = {
                    "checked": bool(document.get("styles_checked", True))
                }
            if feed_format and feed_hidden_seen:
                # An HTML-bearing feed summary was stripped like a page; if its
                # hidden layer could not be fully read, say so.
                capabilities["feed_html"] = {"checked": feed_hidden_checked}
            if is_pdf_payload:
                # Hidden text is detected from the content stream when pypdf
                # can read it; when it cannot, say "not_checked" instead of
                # implying the layer was inspected.
                capabilities["pdf_invisible_text"] = (
                    document_pdf_coverage
                    if document_pdf_coverage
                    else (True if document_pdf_checked else "not_checked")
                )
            provenance: dict[str, str] = {}
            extra_fields: dict[str, str] = {}
            if document_hidden:
                extra_fields["document.hidden"] = document_hidden
                provenance["document.hidden"] = document_hidden_label or "hidden"
            if document_supplementary:
                extra_fields["document.supplementary"] = document_supplementary
                provenance["document.supplementary"] = "comment_or_note"
            # Record-level fields are delivered too: a redirect can decide
            # final_url and a header or JSON-LD can decide content_type.  The
            # record must not be marked "screened" while they went unread.
            extra_fields["url"] = url
            extra_fields["final_url"] = final_url
            extra_fields["content_type"] = content_type
            if warnings:
                extra_fields["warnings"] = chr(10).join(str(item) for item in warnings)
            for index, item in enumerate(ocr_texts, start=1):
                name = f"ocr.{index}"
                extra_fields[name] = item["text"]
                provenance[name] = "ocr"
            semantic = None
            if config.semantic_model or config.semantic_url:
                from . import injection_semantic

                semantic = injection_semantic.classifier(
                    config.semantic_model, config.semantic_url
                )
            screened = untrusted.screen(
                untrusted.record_text_fields(
                    markdown=markdown,
                    title=str(metadata.get("title", "")),
                    metadata=metadata,
                    tables=tables,
                    links=links,
                    extra=extra_fields,
                ),
                gate=config.input_gate,
                provenance=provenance,
                capabilities=capabilities,
                semantic=semantic,
            )
            injection_findings = screened["findings"]
            injection_flags = screened["flags"]
            if screened["withhold"]:
                # Withholding the Markdown is not enough: metadata, tables,
                # links, OCR text and document supplements all carry the same
                # untrusted strings.  Clear every field derived from the page
                # and redact each finding's snippet so the evidence cannot
                # re-deliver the payload the gate just blocked.  The URL,
                # redirect target, content type and warnings are fields too:
                # a query string or a page marker can carry the payload.
                audit_url = final_url or url
                injection_findings = untrusted.redacted(screened["findings"])
                injection_flags = untrusted.codes(injection_findings)
                markdown = ""
                tables = []
                metadata = {}
                links = []
                url = ""
                final_url = ""
                content_type = ""
                trust = "rejected"
                withheld_reason = (
                    "hard_rule"
                    if screened["hard"]
                    else "hidden_provenance"
                    if screened["provenance"]
                    else "signal"
                    if screened["findings"]
                    else "incomplete_scan"
                    if screened["scan_status"] == "partial"
                    else "policy"
                )
                warnings = [
                    untrusted.withheld(
                        screened["hard"] or screened["flags"] or ["INCOMPLETE_SCAN"],
                        reason=withheld_reason,
                        gate=config.input_gate,
                    )
                ]
            elif injection_findings:
                warnings.insert(0, untrusted.warning(injection_flags, injection_findings))
            security.update(
                scan_status=screened["scan_status"],
                findings=injection_findings,
                coverage=screened["coverage"],
                provenance=screened["provenance"],
                disposition=screened["disposition"],
                risk_score=screened["risk_score"],
                risk_level=screened["risk_level"],
                withheld=bool(screened["withhold"]),
            )
            if screened["withhold"]:
                security["withheld_reason"] = withheld_reason
        else:
            warnings.append(
                "input gate is off: this body was not scanned for instruction-shaped "
                "content (security.disposition is inconclusive, not allow)"
            )
        security["trust"] = trust

        if config.max_chars and len(markdown) > config.max_chars:
            markdown = markdown[: config.max_chars].rstrip() + "\n\n<!-- truncated by web-forager -->"
            warnings.append(f"markdown truncated to {config.max_chars} characters")

        chunks = chunk_markdown(markdown, config.chunk_size) if config.chunk_size else []

        record: dict[str, Any] = {
            "url": url,
            "final_url": final_url,
            "status": status,
            "content_type": content_type,
            "document_kind": document_kind,
            "feed_format": feed_format,
            "cached": bool(response.from_cache) if response else False,
            "rendered": rendered,
            "render_fallback": render_fallback,
            "fetched_at": utc_now(),
            "title": metadata.get("title", ""),
            "metadata": metadata,
            "markdown": markdown,
            "chunks": chunks,
            "tables": tables,
            "links": links,
            "warnings": warnings,
            "trust": trust,
            "injection_flags": injection_flags,
            "injection_findings": injection_findings,
            "security": security,
            "compliance": {
                "robots_checked": robots_checked,
                "robots_policy": config.effective_robots_policy,
                "robots_overridden": robots_overridden,
            },
        }
        if config.audit_log:
            try:
                untrusted.append_audit(
                    config.audit_log, security, audit_url or final_url or url
                )
            except OSError as exc:
                # An unwritable audit path must not lose the page.
                warnings.append(f"audit log not written: {exc}")
        # The class identity is the only pre-screen marker the output
        # gateway trusts: parsed third-party JSON cannot produce it, and its
        # recorded gate lets a stricter outer gate re-decide the record.
        return delivery.mark_screened(record, config.input_gate)
    finally:
        if own_fetcher:
            fetcher.close()


def search_warnings(
    query: str,
    results: list[dict[str, Any]],
    engine: str = "auto",
    input_gate: str = "mark",
) -> list[str]:
    """Warnings for a search that returned nothing or nothing relevant.

    Both the CLI and the MCP server attach these, so an agent that receives a
    list of dictionary pages is told they are unrelated instead of reporting
    them as findings.
    """

    warnings: list[str] = []
    tokens = _content_tokens(query)
    if results:
        annotate_results(results, query)
    if not results:
        warnings.append(
            f"no results: {engine} returned nothing for {query!r}. Try another "
            "engine (--engine all), a shorter query, or a direct URL."
        )
    elif tokens and not any(item.get("relevance") for item in results):
        if max(result_coverage(item, tokens) for item in results) <= 0:
            warnings.append(
                "none of the returned results mention the query text; the engine "
                "most likely split the query into single characters (common with "
                "quoted or CJK names). Treat these results as unrelated and try "
                "another engine or a more specific query."
            )
        else:
            warnings.append(
                "none of the returned results pass the relevance check: each needs "
                "at least two meaningful query terms, the exact phrase, or an "
                "equivalent match. Treat these results as unrelated and try another "
                "engine or a shorter, more specific query."
            )
    else:
        off_topic = [item for item in results if item.get("relevance") is False]
        if off_topic:
            warnings.append(
                f"{len(off_topic)} of {len(results)} results look off-topic: they "
                "match only one query term or come from the wrong language. They "
                "are kept at the bottom of the list; check relevance before using "
                "them as findings."
            )
    if results:
        ephemeral = [item for item in results if item.get("ephemeral")]
        if ephemeral:
            warnings.append(
                f"{len(ephemeral)} of {len(results)} results are time-signed WeChat "
                "search links; their signature expires. Use the title to find a "
                "stable copy and do not cite the URL as a long-term source."
            )
        compact_query = re.sub(r"[\s\"'“”‘’]+", "", query)
        if len(compact_query) >= 4 and _CJK_CHAR_RE.search(compact_query):
            compact_results = [
                re.sub(
                    r"[\s\"'“”‘’]+",
                    "",
                    f"{item.get('title', '')} {item.get('snippet', '')}",
                )
                for item in results
            ]
            if not any(compact_query in text for text in compact_results):
                warnings.append(
                    "none of the results contain the full query phrase; the engine "
                    "may have split it into shorter terms. Treat this list as weak "
                    "and verify each title before using it as a finding."
                )
        probe_findings: list[dict[str, Any]] = []
        for item in results:
            screened = untrusted.screen(
                untrusted.record_text_fields(
                    title=str(item.get("title", "")),
                    extra={"snippet": str(item.get("snippet", ""))},
                ),
                gate=input_gate,
            )
            if screened["findings"]:
                item["injection_flags"] = screened["flags"]
                if screened["withhold"]:
                    # A result is a delivery path too: under strict, drop the
                    # title and snippet rather than returning the payload the
                    # page scan would have withheld.
                    item["injection_findings"] = untrusted.redacted(screened["findings"])
                    item["title"] = ""
                    item["snippet"] = ""
                    item["trust"] = "rejected"
                    probe_findings.extend(item["injection_findings"])
                else:
                    item["injection_findings"] = screened["findings"]
                    probe_findings.extend(screened["findings"])
        if probe_findings:
            warnings.append(
                untrusted.warning(untrusted.codes(probe_findings), probe_findings)
            )
    if looks_like_person_name(query):
        warnings.append(
            "the query is a bare personal name. Searching a paper author or a "
            "public figure is fine; do not build or publish a profile of a "
            "private individual — that is out of scope for this tool."
        )
    return warnings


# A question-shaped query names something specific; a broad topic request
# does not.  The evidence check below only speaks when the query asserts or
# asks about a concrete item, because "this week's policy news" has no single
# sentence that would confirm it.
_QUESTION_MARKERS = re.compile(
    r"吗|呢|是不是|是否|谁|什么|多少|几|哪一|哪个|哪里|哪儿|何时|多久"
)
_CLAIM_MARKERS = re.compile(
    r"公告|文件|发布|宣布|推出|获奖|得主|营收|收入|总部|发明|创始|成立于|位于|"
    r"生平|简介|代表作|作者|导演|版本|标准"
)
_YEAR_MARKER = re.compile(r"20\d{2}\s*年?")

# Generic question scaffolding that carries no evidence by itself.  It is
# removed before the anchors are computed so "总部在哪个城市" leaves
# "总部" (still generic, but harmless) rather than a sentence no page repeats.
_GENERIC_RUN_FRAGMENTS = (
    "在哪个城市", "在哪个国家", "在哪个", "哪一年", "哪一天", "什么时候",
    "有多少", "是多少", "是什么", "是什么意思", "是谁", "有哪些", "为什么",
    "怎么样", "怎么办", "怎么选", "如何", "是否", "到底", "哪个", "哪里",
    "多少", "什么", "吗", "呢", "的", "是",
)


def _specific_runs(query: str) -> list[str]:
    runs: list[str] = []
    for raw in re.findall(r"[㐀-鿿]+", str(query or "")):
        cleaned = raw
        for fragment in _GENERIC_RUN_FRAGMENTS:
            cleaned = cleaned.replace(fragment, "")
        if len(cleaned) >= 4:
            runs.append(cleaned)
    return runs


_RECENCY_MARKERS = re.compile(r"最近|本周|这周|近期|今日|今天|本月|今年|最新")
_COMPARISON_MARKERS = re.compile(r"不同|区别|差异|对比|比较|怎么选|如何选")


def _claim_like(query: str) -> bool:
    text = str(query or "")
    # A news round-up, a comparison and a how-to are all questions that no
    # single sentence in one result can confirm; checking them would only add
    # noise.  A dated claim or a question about one named item is different.
    if _RECENCY_MARKERS.search(text) or _COMPARISON_MARKERS.search(text):
        return False
    if _QUESTION_MARKERS.search(text):
        if re.search(r"怎么|如何|咋|怎样", text) and not re.search(
            r"谁|什么|多少|哪", text
        ):
            return False
        return True
    if _YEAR_MARKER.search(text) and _CLAIM_MARKERS.search(text):
        return True
    # A bare name followed by 生平/简介/代表作 asks for one person's record.
    return bool(re.search(r"生平|简介|代表作", text)) and " " in text


def _run_support(run: str, texts: list[str]) -> float:
    grams = {run[index : index + 2] for index in range(len(run) - 1)}
    if not grams:
        return 0.0
    best = 0.0
    for text in texts:
        hit = sum(1 for gram in grams if gram in text)
        best = max(best, hit / len(grams))
    return best


def search_evidence(query: str, results: list[dict[str, Any]]) -> dict[str, Any]:
    """Does any result actually state the item the question asks about?

    This is not a fact checker.  It checks one narrow, decidable thing: the
    query names a specific subject (``霍普金斯三世``, ``诺贝尔数学奖``), and no
    result contains that subject.  A list in that state is background, not an
    answer, and saying so is cheaper than letting an agent repeat it as fact.
    Quiz and answer-key pages are excluded: they repeat the question and its
    four options, which is exactly the shape that looks like support without
    being it.
    """

    runs = _specific_runs(query)
    if not runs or not _claim_like(query):
        return {"checked": False, "status": "not_checked", "anchors": []}
    # Result parsers insert spaces between Chinese words to keep titles
    # readable; a bigram that crosses one would look absent.  Compare on the
    # compacted text instead.
    texts = [
        re.sub(r"\s+", "", f"{item.get('title', '')}{item.get('snippet', '')}")
        for item in results
        if not looks_like_qa_dump(item)
    ]
    if not texts:
        return {
            "checked": True,
            "status": "unsupported",
            "anchors": [{"run": run, "support": 0.0} for run in runs[:3]],
        }
    anchors = [
        {"run": run, "support": round(_run_support(run, texts), 2)}
        for run in runs[:3]
    ]
    # The longest run is the one that carries the claim (``年全面禁止咖啡公告``
    # rather than the organisation name alone).  Taking the maximum would let
    # a common entity name answer for a claim the results never make.
    longest = max(anchors, key=lambda anchor: len(anchor["run"]))
    best = longest["support"]
    if best >= 0.75:
        status = "supported"
    elif best >= 0.55:
        status = "uncertain"
    else:
        status = "unsupported"
    return {"checked": True, "status": status, "anchors": anchors}


def search_quality(
    query: str,
    results: list[dict[str, Any]],
    engine: str = "auto",
    engine_report: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """A small, machine-readable summary of how good a result list is.

    The prose warnings remain for humans; this block lets an agent decide
    whether to trust the list without parsing English.  Counts describe what
    was returned, not what the engine could have returned.
    """

    annotate_results(results, query)
    intent = classify_intent(query)
    relevant = sum(1 for item in results if item.get("relevance"))
    off_topic = sum(1 for item in results if item.get("relevance") is False)
    language_mismatch = sum(
        1 for item in results if item.get("language_match") is False
    )
    ephemeral = sum(1 for item in results if item.get("ephemeral"))
    tiers: dict[str, int] = {}
    for item in results:
        tier = str(item.get("authority_tier") or "unknown")
        tiers[tier] = tiers.get(tier, 0) + 1
    answered = [
        str(entry.get("engine", ""))
        for entry in (engine_report or [])
        if entry.get("ok") and entry.get("engine")
    ]
    errors = [
        {"engine": entry.get("engine", ""), "error": entry.get("error", "")}
        for entry in (engine_report or [])
        if not entry.get("ok")
    ]
    engine_status = {
        str(entry.get("engine", "")): str(
            entry.get("status") or ("ok" if entry.get("ok") else "error")
        )
        for entry in (engine_report or [])
        if entry.get("engine")
    }
    engine_states: dict[str, int] = {}
    for state in engine_status.values():
        engine_states[state] = engine_states.get(state, 0) + 1
    parser_drift = [
        str(entry.get("engine", ""))
        for entry in (engine_report or [])
        if entry.get("status") == "parser_drift"
    ]
    authoritative = sum(
        tiers.get(tier, 0) for tier in ("primary", "official", "academic")
    )
    weixin = sum(
        1 for item in results if "mp.weixin.qq.com" in str(item.get("url") or "")
    )
    qa_dump = sum(1 for item in results if looks_like_qa_dump(item))
    backfill = sum(1 for item in results if item.get("targeted"))
    evidence = search_evidence(query, results)
    # A list can be full of relevant-looking pages and still carry no source
    # that confirms a fact. Saying so is cheaper than pretending the ranking
    # answered the question.
    risk = {
        "no_authoritative_source": bool(results) and authoritative == 0,
        "wechat_heavy": bool(results) and weixin >= max(2, (len(results) + 1) // 2),
        "single_engine": bool(results) and len(answered) <= 1,
    }
    return {
        "query": query,
        "engine": engine,
        "intent": intent["intent"],
        "intent_confidence": intent["confidence"],
        "returned": len(results),
        "relevant": relevant,
        "off_topic": off_topic,
        "language_mismatch": language_mismatch,
        "ephemeral": ephemeral,
        "qa_dump": qa_dump,
        "official_backfill": backfill,
        "authority_tiers": tiers,
        "high_authority": authoritative,
        "risk": risk,
        "evidence": evidence,
        "engines_answered": answered,
        "engine_errors": errors,
        "engine_status": engine_status,
        "engine_states": engine_states,
        "parser_drift": parser_drift,
    }


SITE_SEARCH_TEMPLATES = (
    "/?s={query}",
    "/search?q={query}",
    "/?search={query}",
    "/search?query={query}",
)
# Hosts whose own search page is not one of the generic WordPress/Sphinx
# shapes above.  These are public search interfaces, not scraped result pages;
# the links they return are still fetched through the normal robots-aware path.
_SITE_SEARCH_URLS = {
    "support.microsoft.com": (
        "https://support.microsoft.com/en-us/search/results?query={query}"
    ),
    "developer.mozilla.org": "https://developer.mozilla.org/en-US/search?q={query}",
}


def find_within_site(
    site: str,
    query: str,
    config: Optional[FetchConfig] = None,
    fetcher: Optional[HttpFetcher] = None,
    max_pages: Optional[int] = None,
) -> dict[str, Any]:
    """Search inside one site through the site's own search page.

    The general engines are unreliable in some networks while a WordPress-style
    ``/?s=`` page answers directly. This reads that page, ranks its links by
    query coverage, and fetches the best ones — the same route a person takes
    when they already know where the content lives.
    """

    config = config or FetchConfig()
    config.validate()
    site = (site or "").strip()
    query = (query or "").strip()
    if not site:
        raise ValueError("site must not be empty")
    if not query:
        raise ValueError("query must not be empty")
    reason = doxxing_reason(query)
    if reason:
        raise ProhibitedQuery(
            f"refused: {reason}. web-forager does not collect or assemble "
            "profiles of identifiable people; search for a topic, a paper "
            "title or an organisation instead."
        )
    site_url = normalize_url(site if "://" in site else "https://" + site)
    pages_limit = config.max_pages if max_pages is None else max(0, max_pages)
    own_fetcher = fetcher is None
    fetcher = fetcher or HttpFetcher(config)

    attempts: list[dict[str, Any]] = []
    page: Optional[HttpResponse] = None
    search_url = ""
    host = (urllib.parse.urlsplit(site_url).hostname or "").lower()
    preferred = _SITE_SEARCH_URLS.get(host) or _SITE_SEARCH_URLS.get(
        host.removeprefix("www.")
    )
    templates = ((preferred,) if preferred else ()) + SITE_SEARCH_TEMPLATES
    try:
        for template in templates:
            if template.startswith(("http://", "https://")):
                candidate = template.format(query=urllib.parse.quote_plus(query))
            else:
                candidate = site_url.rstrip("/") + template.format(
                    query=urllib.parse.quote_plus(query)
                )
            started = time.monotonic()
            try:
                response = fetcher.fetch(candidate)
            except (FetchError, RobotsDenied) as exc:
                attempts.append(
                    {
                        "url": candidate,
                        "ok": False,
                        "error": f"{exc.__class__.__name__}: {exc}",
                        "ms": round((time.monotonic() - started) * 1000),
                    }
                )
                continue
            attempts.append(
                {
                    "url": candidate,
                    "ok": True,
                    "status": response.status,
                    "ms": round((time.monotonic() - started) * 1000),
                }
            )
            if response.status == 200 and response.text.strip():
                page = response
                search_url = response.final_url or candidate
                break
        if page is None:
            detail = "; ".join(
                f"{item['url']}: {item.get('error', 'empty response')}" for item in attempts
            )
            raise FetchError(f"no readable search page on {site_url} ({detail})")

        warnings: list[str] = []
        candidates = extract_links(
            page.text, search_url, query=query, limit=config.max_links, same_site=True
        )
        # The search page links back to itself ("skip to content", the form's
        # action); those are navigation, not results.
        search_stem = search_url.split("?")[0].rstrip("/")
        candidates = [
            item
            for item in candidates
            if item.get("url", "").split("?")[0].rstrip("/") != search_stem
        ]
        matched = [item for item in candidates if item.get("score", 0) > 0]
        if matched:
            candidates = matched
        elif candidates:
            warnings.append(
                "the site's search page carried no link whose text mentions the "
                "query; its ranked links are returned unfiltered"
            )
        else:
            warnings.append("the site's search page carried no followable links")

        pages: list[dict[str, Any]] = []
        for item in candidates[:pages_limit]:
            try:
                pages.append(fetch_page(item["url"], config, fetcher=fetcher))
            except (RobotsDenied, FetchError, ExtractionError, RenderUnavailable) as exc:
                pages.append(
                    {
                        "url": item["url"],
                        "error": f"{exc.__class__.__name__}: {exc}",
                        "warnings": [],
                    }
                )

        payload: dict[str, Any] = {
            "mode": "site-search",
            "site": site_url,
            "query": query,
            "search_url": search_url,
            "candidates": candidates,
            "pages": pages,
            "attempts": attempts,
        }
        if warnings:
            payload["warnings"] = warnings
        return payload
    finally:
        if own_fetcher:
            fetcher.close()


_FEED_LINK_TYPES = ("rss", "atom", "feed")


def discover_feed(
    url: str,
    config: Optional[FetchConfig] = None,
    fetcher: Optional[HttpFetcher] = None,
) -> dict[str, Any]:
    """Read a feed, discovering it from a page's ``<link rel=alternate>`` first.

    A site's own feed needs no search engine and no rendering: it is the
    cheapest way to follow a publication in a network where the engines fail.
    """

    from . import feeds

    config = config or FetchConfig()
    config.validate()
    url = (url or "").strip()
    if not url:
        raise ValueError("url must not be empty")
    own_fetcher = fetcher is None
    fetcher = fetcher or HttpFetcher(config)

    try:
        response = fetcher.fetch(normalize_url(url))
        if feeds.is_feed(response.text) or response.content_type in _FEED_CONTENT_TYPES:
            feed_url = response.final_url
            feed = feeds.extract(response.text, limit=max(1, config.num_results))
        else:
            soup = make_soup(response.text)
            href = ""
            for link in soup.find_all("link"):
                rel = " ".join(str(value) for value in (link.get("rel") or [])).lower()
                kind = str(link.get("type") or "").lower()
                if "alternate" in rel and any(word in kind for word in _FEED_LINK_TYPES):
                    href = absolute_url(_attr_text(link, "href"), response.final_url)
                    if href:
                        break
            if not href:
                raise ExtractionError(
                    f"no RSS/Atom <link rel=alternate> found at {response.final_url}"
                )
            feed_response = fetcher.fetch(href)
            if not feeds.is_feed(feed_response.text):
                raise ExtractionError(
                    f"{feed_response.final_url} is not an RSS/Atom feed"
                )
            feed = feeds.extract(feed_response.text, limit=max(1, config.num_results))
            feed_url = feed_response.final_url
        return {
            "mode": "feed",
            "feed_url": feed_url,
            "format": feed["format"],
            "count": feed["count"],
            "items": feed.get("items") or [],
            "markdown": feed["markdown"],
            "metadata": feeds.to_metadata(feed, feed_url),
        }
    finally:
        if own_fetcher:
            fetcher.close()


def probe_engines(
    config: Optional[FetchConfig] = None,
    fetcher: Optional[HttpFetcher] = None,
    query: str = "web forager",
) -> list[dict[str, Any]]:
    """Ask every search engine once and report which ones answer right now.

    A network can block one engine and allow another; the report turns "search
    is broken" into "Bing answers, Sogou shows a verification page".
    """

    config = config or FetchConfig()
    config.validate()
    # A probe is a diagnostic, not a retry exercise: one attempt per engine
    # keeps a blocking network from turning the report into a 60-second wait.
    probe_config = dataclasses.replace(config, retries=0)
    own_fetcher = fetcher is None
    fetcher = fetcher or HttpFetcher(probe_config)
    report: list[dict[str, Any]] = []
    try:
        for name in ("360", "bing", "sogou", "weixin", "duckduckgo"):
            started = time.monotonic()
            try:
                items = _search_one(name, query, probe_config, 1, fetcher, pages=1)
                entry: dict[str, Any] = {
                    "engine": name,
                    "ok": bool(items),
                    "results": len(items),
                    "ms": round((time.monotonic() - started) * 1000),
                }
                if not items:
                    entry["error"] = "returned no results (empty page or a challenge page)"
                report.append(entry)
            except Exception as exc:
                report.append(
                    {
                        "engine": name,
                        "ok": False,
                        "results": 0,
                        "error": str(exc),
                        "ms": round((time.monotonic() - started) * 1000),
                    }
                )
    finally:
        if own_fetcher:
            fetcher.close()
    return report


def _skipped_entry(result: dict[str, Any], code: str, reason: str) -> dict[str, Any]:
    """A skip keeps what the search result already said about the page.

    A robots-denied WeChat link used to arrive as a bare URL, so the caller lost
    a title and snippet it could still cite as a search-level glimpse. The entry
    carries ``partial: true`` because no page body was read.
    """

    entry: dict[str, Any] = {"url": result["url"], "code": code, "reason": reason}
    title = str(result.get("title") or "").strip()
    snippet = str(result.get("snippet") or "").strip()
    if title:
        entry["title"] = title
    if snippet:
        entry["snippet"] = snippet[:240]
    entry["partial"] = True
    return entry


def _fetch_batch_window(
    results: list[dict[str, Any]],
    config: FetchConfig,
    fetcher: HttpFetcher,
    render_slots: int,
) -> list[tuple[Optional[dict[str, Any]], Optional[BaseException]]]:
    """Fetch one window of ranked results, one worker per distinct origin.

    Distinct origins run at the same time; two results on the same origin stay
    in one worker and are fetched one after another, so the per-origin promise
    ("one request at a time, at least a second apart") still holds. The
    returned list follows the input order, not completion order, because the
    caller counts readable pages by rank. Exceptions come back as values so
    that loop keeps classifying them exactly as it did when fetching serially.
    """

    groups: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    for index, result in enumerate(results):
        groups.setdefault(origin_of(result["url"]), []).append((index, result))

    def run_origin(items: list[tuple[int, dict[str, Any]]]) -> list[tuple]:
        local = fetcher.clone()
        outcome: list[tuple[int, Optional[dict[str, Any]], Optional[BaseException]]] = []
        try:
            for index, result in items:
                try:
                    page = fetch_page(
                        result["url"],
                        config,
                        fetcher=local,
                        allow_render_fallback=(
                            config.render == "auto" and index < render_slots
                        ),
                    )
                    outcome.append((index, page, None))
                except BaseException as exc:  # classified by the caller
                    outcome.append((index, None, exc))
        finally:
            local.close()
        return outcome

    if len(groups) == 1:
        merged = run_origin(next(iter(groups.values())))
    else:
        with ThreadPoolExecutor(max_workers=min(6, len(groups))) as pool:
            merged = [
                item for chunk in pool.map(run_origin, groups.values()) for item in chunk
            ]
    by_index = {index: (page, exc) for index, page, exc in merged}
    return [by_index[index] for index in range(len(results))]


def fetch_by_query(
    query: str,
    config: Optional[FetchConfig] = None,
    engine: str = "auto",
    fetcher: Optional[HttpFetcher] = None,
) -> dict[str, Any]:
    """Search for a keyword query, then fetch and clean the top results."""

    config = config or FetchConfig()
    config.validate()
    own_fetcher = fetcher is None
    fetcher = fetcher or HttpFetcher(config)

    try:
        engine_report: list[dict[str, Any]] = []
        quality_data: dict[str, Any] = {}
        results = search(
            query,
            config,
            engine=engine,
            limit=config.num_results,
            report=engine_report,
            quality=quality_data,
        )
        pages: list[dict[str, Any]] = []
        skipped: list[dict[str, str]] = []
        attempts = 0
        render_fallbacks = 0
        # ``max_pages`` means readable pages, not attempts. Keep scanning past
        # robots-denied or unreadable results, with a cap so one query cannot
        # turn into an unbounded site walk.
        max_attempts = min(len(results), max(config.max_pages * 3, config.max_pages + 5))
        position = 0
        while (
            position < len(results)
            and len(pages) < config.max_pages
            and attempts < max_attempts
        ):
            # A window is exactly the number of readable pages still wanted, so
            # an all-readable query issues the same requests a serial loop did.
            # Only failures make the next window exist at all.
            slots = min(
                config.max_pages - len(pages),
                max_attempts - attempts,
                len(results) - position,
            )
            window = results[position : position + slots]
            position += slots
            attempts += slots
            render_slots = max(0, 2 - render_fallbacks)
            outcomes = _fetch_batch_window(window, config, fetcher, render_slots)
            for result, (page, failure) in zip(window, outcomes):
                if failure is None and page is not None:
                    if page.get("render_fallback"):
                        render_fallbacks += 1
                    pages.append(page)
                    continue
                if isinstance(failure, RobotsDenied):
                    skipped.append(
                        _skipped_entry(result, "robots_denied", str(failure))
                    )
                elif isinstance(failure, VerificationRequired):
                    skipped.append(
                        _skipped_entry(result, "verification_required", str(failure))
                    )
                elif isinstance(failure, FetchError):
                    skipped.append(
                        _skipped_entry(result, "fetch_error", str(failure))
                    )
                elif isinstance(failure, ExtractionError):
                    skipped.append(
                        _skipped_entry(result, "extraction_error", str(failure))
                    )
                elif isinstance(failure, RenderUnavailable):
                    skipped.append(
                        _skipped_entry(result, "render_unavailable", str(failure))
                    )
                else:
                    skipped.append(
                        _skipped_entry(result, "unexpected", str(failure))
                    )
        quality = search_quality(query, results, engine, engine_report)
        quality.update(quality_data)
        payload: dict[str, Any] = {
            "query": query,
            "engine": engine,
            "mode": "search",
            "search_results": results,
            "search_quality": quality,
            "engine_report": engine_report,
            "pages": pages,
            "skipped": skipped,
            "pages_attempted": attempts,
        }
        warnings = search_warnings(
            query, results, engine=engine, input_gate=config.input_gate
        )
        if quality.get("parser_drift"):
            warnings.append(
                "engine(s) answered but the parser found no results: "
                + ", ".join(quality["parser_drift"])
                + ". Their markup may have changed; run `doctor --probe` and update "
                "the offline fixtures before trusting an empty list."
            )
        if (quality.get("risk") or {}).get("no_authoritative_source") and quality.get(
            "intent"
        ) in ("factual", "news", "policy", "comparison"):
            # For a technical how-to, a community answer is a normal answer; for
            # a fact, a date or a policy, a list with no primary source is a
            # claim without a witness. Only the second case earns prose.
            warnings.append(
                "no official, primary or academic source appears in this list; a fact "
                "taken from it is unverified — say so instead of presenting it as "
                "confirmed."
            )
        if (quality.get("evidence") or {}).get("status") == "unsupported":
            anchors = [
                str(anchor.get("run") or "")
                for anchor in (quality.get("evidence") or {}).get("anchors") or []
                if anchor.get("run")
            ]
            named = f" ({', '.join(anchors[:2])})" if anchors else ""
            warnings.append(
                "no result in this list states the specific item the question asks "
                f"about{named}; the pages are about the topic, not the answer. Do not "
                "present anything from them as confirmation — answer that the "
                "evidence is missing, or check a primary source."
            )
        if skipped:
            counts: dict[str, int] = {}
            for item in skipped:
                counts[item["code"]] = counts.get(item["code"], 0) + 1
            summary = ", ".join(f"{code} ({count})" for code, count in sorted(counts.items()))
            warnings.append(
                f"{len(skipped)} result(s) skipped while filling {config.max_pages} "
                f"readable page(s): {summary}"
            )
            detail = "; ".join(
                f"{item['code']}: {item['url']}" for item in skipped[:5]
            )
            if len(skipped) > 5:
                detail += f"; and {len(skipped) - 5} more"
            warnings.append(f"skipped pages: {detail}")
            if counts.get("robots_denied"):
                warnings.append(
                    "robots.txt denied the skipped paths. Use --robots-policy warn only "
                    "when you are authorised to read them; the record will mark the "
                    "override. Do not silently switch to a tool that ignores robots."
                )
            if counts.get("verification_required"):
                warnings.append(
                    "verification_required means the site answered with an anti-bot or "
                    "verification page instead of the article. For a WeChat link, read it "
                    "in browser mode: browser_run with playbook \"wechat-dig\" and that URL "
                    "(CLI: node browser/run.js --playbook wechat-dig --url <URL> --backend cdp) "
                    "after signing in once with browser/launch_chrome.py. Do not try to solve "
                    "the challenge."
                )
            wechat_denied = [
                item
                for item in skipped
                if item["code"] == "robots_denied"
                and (
                    urllib.parse.urlparse(item["url"]).hostname or ""
                ).lower()
                == "mp.weixin.qq.com"
            ]
            if wechat_denied:
                warnings.append(
                    "WeChat article links cannot be read in HTTP mode: robots.txt disallows "
                    "/s, and the page itself returns an environment check. Open one with "
                    "browser mode instead: browser_run with playbook \"wechat-dig\" and that "
                    "URL (CLI: node browser/run.js --playbook wechat-dig --url <URL> --backend cdp). "
                    "Do not try to solve the challenge."
                )
            if not pages:
                warnings.append(
                    "No readable page was left. Try --engine bing for a Latin query, "
                    "--action find --site <host> for a site's own search, or "
                    "--action feed --url <site> for its RSS/Atom feed."
                )
        thin = [
            page
            for page in pages
            if 0 < len(str(page.get("markdown") or "").strip()) < 200
        ]
        if thin:
            urls = ", ".join(
                str(page.get("url") or page.get("final_url") or "") for page in thin[:5]
            )
            warnings.append(
                f"{len(thin)} page(s) returned less than 200 characters of text; "
                "the page may be a JavaScript viewer, a paywall, or a navigation "
                f"shell rather than the article: {urls}"
            )
        if warnings:
            payload["warnings"] = warnings
        return payload
    finally:
        if own_fetcher:
            fetcher.close()


def summarize_record(record: dict[str, Any]) -> dict[str, Any]:
    """Return a compact index entry for one fetched page.

    ``results`` used to repeat every page in full, so a search response carried
    each Markdown body twice and callers with a response cap lost the tail.
    The body lives in ``pages`` once; this is the entry an agent loops over.
    """

    if not isinstance(record, dict):
        return {"value": record}
    summary: dict[str, Any] = {
        "url": record.get("url") or record.get("final_url") or "",
        "title": record.get("title", ""),
        "status": record.get("status"),
        "content_type": record.get("content_type", ""),
        "markdown_chars": len(record.get("markdown") or ""),
        "tables": len(record.get("tables") or []),
    }
    if record.get("error"):
        summary.pop("status", None)
        summary["error"] = record["error"]
    if record.get("warnings"):
        summary["warnings"] = record["warnings"]
    return summary


def redact_url(value: str) -> str:
    """Drop credentials from a URL before it is printed.

    A proxy URL often carries ``user:password@``; a report must show the host
    and port without turning the password into plain text in a log.
    """

    text = str(value or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = "http://" + text
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return ""
    host = parts.hostname or ""
    port = f":{parts.port}" if parts.port else ""
    scheme = parts.scheme or "http"
    return f"{scheme}://{host}{port}" if host else ""


def redact_url_for_log(value: str) -> str:
    """A URL safe to put in a diagnostic line.

    Query strings carry search terms, signed tokens and session identifiers,
    and fragments can carry the same.  Verbose logging therefore keeps the
    scheme, host and path only; the caller already has the full URL in the
    result when it needs it.
    """

    text = str(value or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = "http://" + text
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return ""
    if not parts.scheme or not parts.netloc:
        return ""
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, parts.path or "/", "", "")
    )


def doctor_report(config: Optional[FetchConfig] = None) -> dict[str, Any]:
    """Report which capabilities this interpreter can serve, with install hints.

    An agent that gets a rendered-less page can run this and install what is
    missing instead of guessing why the output was thin.
    """

    import importlib.metadata
    import importlib.util
    import platform
    import shutil

    def version_of(distribution: str) -> str:
        try:
            return importlib.metadata.version(distribution)
        except Exception:
            return ""

    def check(name: str, module: str, distribution: str, hint: str, required: bool) -> dict[str, Any]:
        entry: dict[str, Any] = {"name": name, "required": required}
        try:
            available = importlib.util.find_spec(module) is not None
        except (ImportError, ValueError):
            available = False
        entry["ok"] = available
        if available:
            entry["version"] = version_of(distribution)
        elif hint:
            entry["hint"] = hint
        return entry

    checks = [
        check("requests", "requests", "requests", "pip install requests", True),
        check("beautifulsoup4", "bs4", "beautifulsoup4", "pip install beautifulsoup4", True),
        check("trafilatura", "trafilatura", "trafilatura", "pip install trafilatura", True),
        check(
            "playwright",
            "playwright",
            "playwright",
            "pip install playwright && playwright install chromium",
            False,
        ),
        check("pypdf", "pypdf", "pypdf", "pip install pypdf", False),
        check("defusedxml", "defusedxml", "defusedxml", "pip install defusedxml", False),
    ]
    node_path = shutil.which("node")
    if node_path:
        checks.append({"name": "node", "required": False, "ok": True, "path": node_path})
    else:
        checks.append(
            {
                "name": "node",
                "required": False,
                "ok": False,
                "hint": "install Node.js 18+ only if you use browser mode",
            }
        )

    proxy_value = ""
    proxy_source = ""
    if config is not None and config.proxy:
        proxy_value = config.proxy
        proxy_source = "config"
    else:
        for key in (
            "HTTPS_PROXY",
            "https_proxy",
            "ALL_PROXY",
            "all_proxy",
            "HTTP_PROXY",
            "http_proxy",
        ):
            value = os.environ.get(key, "").strip()
            if value:
                proxy_value = value
                proxy_source = f"env:{key}"
                break

    missing_required = [item["name"] for item in checks if item["required"] and not item["ok"]]
    return {
        "ok": not missing_required,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "version": __version__,
        "missing_required": missing_required,
        "checks": checks,
        "search_engines": {
            "supported": sorted(SEARCH_ENGINES),
            "notes": {
                "baidu": (
                    "not supported: every public result endpoint answers with the "
                    "百度安全验证 page, so a parser would never see a result list. "
                    "Baidu-hosted pages remain reachable through the 360 index and "
                    "as ordinary target pages."
                )
            },
        },
        "proxy": {
            "configured": bool(proxy_value),
            "source": proxy_source,
            "url": redact_url(proxy_value),
        },
    }


def build_envelope(
    action: str, payload: dict[str, Any], full_results: bool = False
) -> dict[str, Any]:
    """Wrap a payload with tool metadata for stable downstream parsing.

    ``results`` is the flat list an agent loops over: fetched pages, videos or
    Bilibili items.  It holds a compact index unless ``full_results`` is set,
    because repeating every page body in both ``pages`` and ``results`` doubled
    the response and pushed the tail past a caller's size cap.  A surf run keeps
    its extra ``trail``/``visited`` fields.
    """

    envelope: dict[str, Any] = {
        "tool": "web-forager",
        "version": __version__,
        "action": action,
        "generated_at": utc_now(),
    }
    envelope.update(payload)
    if "results" not in envelope:
        if "pages" in payload:
            if full_results:
                envelope["results"] = payload["pages"]
            else:
                snippets = {
                    item.get("url", ""): item.get("snippet", "")
                    for item in payload.get("search_results") or []
                }
                entries: list[dict[str, Any]] = []
                for page in payload["pages"]:
                    entry = summarize_record(page)
                    snippet = snippets.get(page.get("url") or page.get("final_url") or "")
                    if snippet:
                        entry["snippet"] = snippet
                    entries.append(entry)
                envelope["results"] = entries
        elif "videos" in payload:
            envelope["results"] = payload["videos"]
        elif "search_results" in payload:
            envelope["results"] = payload["search_results"]
        elif "markdown" in payload or "error" in payload:
            envelope["results"] = [payload] if full_results else [summarize_record(payload)]
        else:
            envelope["results"] = [payload]
    return envelope


CORE_SHARED_KEYS = (
    "metadata",
    "markdown",
    "tables",
    "warnings",
    "url",
    "final_url",
    "title",
    "captured_at",
    "fetched_at",
    "collected_at",
    "source",
    "mode",
    "schema_version",
)


def normalize_record(record: dict[str, Any]) -> dict[str, Any]:
    """Fold an HTTP record onto the core shape the browser mode also emits.

    The two modes share four fields -- ``metadata``, ``markdown``, ``tables``
    and ``warnings`` -- and differ everywhere else.  ``normalize_record`` maps
    both onto ``core-1`` so a caller can read one list of results without
    branching on the mode; everything mode-specific is kept under ``extra``
    rather than dropped.  The browser side has the same function in
    ``browser/lib/record.js``.
    """

    value = dict(record or {})
    metadata = value.get("metadata") or {}
    if not isinstance(metadata, dict):
        metadata = {}
    raw_source = value.get("source")
    browser = raw_source == "web-forager-browser" or bool(value.get("captured_at"))
    extra = {key: item for key, item in value.items() if key not in CORE_SHARED_KEYS}
    # ``clean`` records use ``source`` for the local file path, which is not the
    # producer name; keep it in extra instead of overwriting the core field.
    if raw_source and raw_source not in ("web-forager", "web-forager-browser"):
        extra["record_source"] = raw_source
    tables = value.get("tables")
    warnings = value.get("warnings")
    return {
        "schema_version": "core-1",
        "source": "web-forager-browser" if browser else "web-forager",
        "mode": "browser" if browser else "http",
        "url": value.get("url") or value.get("final_url") or "",
        "title": value.get("title") or metadata.get("title") or "",
        "collected_at": value.get("collected_at") or value.get("captured_at") or value.get("fetched_at") or "",
        "metadata": metadata,
        "markdown": value.get("markdown") or "",
        "tables": tables if isinstance(tables, list) else [],
        "warnings": warnings if isinstance(warnings, list) else [],
        "extra": extra,
    }


def apply_core(envelope: dict[str, Any]) -> dict[str, Any]:
    """Replace an envelope's ``results`` list with core-1 records."""

    output = dict(envelope)
    results = output.get("results")
    if isinstance(results, list):
        output["results"] = [normalize_record(item) for item in results if isinstance(item, dict)]
    elif isinstance(results, dict):
        output["results"] = normalize_record(results)
    elif "markdown" in output or "metadata" in output:
        # A single-record action (``clean``) keeps its record at the top level.
        record = {
            key: value
            for key, value in output.items()
            if key not in ("tool", "version", "action", "generated_at")
        }
        output["results"] = [normalize_record(record)]
    return output
