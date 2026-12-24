"use strict";

// Refuse browser navigation to this machine, the LAN or a cloud metadata
// service. The HTTP side has the same guard (scripts/engine.py); this one is
// used for page navigations and for every subresource Chromium asks for, so a
// hostile page cannot probe http://127.0.0.1:... from inside the browser.
//
// A host that does not resolve is refused: the browser resolves names again
// on its own, so "let it fail there" is not a boundary.

const dns = require("node:dns").promises;
const net = require("node:net");

const { ActorError } = require("./errors");
const {
  DEFAULT_DNS_INFLIGHT,
  DEFAULT_DNS_TIMEOUT_MS,
  allowPrivateEnabled,
  createNetworkLimiter,
  parseAllowPrivate,
  strictIsolation,
} = require("./network-policy");

// Every netguard resolution shares this process-wide in-flight cap, even when
// a caller does not pass the bridge's limiter (pre-navigation checks, robots).
// Callers in the browser bridge pass the same limiter used by the pinning
// proxy and route fetch so the DNS budget is unified across all paths.
const DEFAULT_DNS_LIMITER = createNetworkLimiter({
  dnsInflightMax: DEFAULT_DNS_INFLIGHT,
  dnsTimeoutMs: DEFAULT_DNS_TIMEOUT_MS,
});

const V4_RANGES = [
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
  "224.0.0.0/4",
  "240.0.0.0/4",
  "255.255.255.255/32",
].map((cidr) => {
  const [base, bits] = cidr.split("/");
  return { base: v4ToInt(base), mask: bitsToMask(Number(bits)) };
});

const DNS_TTL_MS = 60_000;
const DNS_NEGATIVE_TTL_MS = 60_000;
const DNS_CACHE_MAX = 256;
const dnsCache = new Map();

function rememberDns(host, entry) {
  // A hostile page can mint an unlimited number of subdomains; the cache must
  // stay bounded even though entries also expire by time.
  if (!dnsCache.has(host) && dnsCache.size >= DNS_CACHE_MAX) {
    const oldest = dnsCache.keys().next().value;
    if (oldest !== undefined) dnsCache.delete(oldest);
  }
  dnsCache.set(host, entry);
}

function v4ToInt(ip) {
  const parts = ip.split(".").map(Number);
  return (((parts[0] << 24) >>> 0) + (parts[1] << 16) + (parts[2] << 8) + parts[3]) >>> 0;
}

function bitsToMask(bits) {
  return bits === 0 ? 0 : (0xffffffff << (32 - bits)) >>> 0;
}

function isBlockedIpv4(ip) {
  const value = v4ToInt(ip);
  return V4_RANGES.some((range) => ((value & range.mask) >>> 0) === ((range.base & range.mask) >>> 0));
}

function ipv6ToBigInt(raw) {
  const ip = String(raw).toLowerCase().split("%")[0];
  if (!ip.includes(":")) return null;
  const halves = ip.split("::");
  if (halves.length > 2) return null;
  const left = halves[0] ? halves[0].split(":") : [];
  const right = halves.length === 2 && halves[1] ? halves[1].split(":") : [];
  let groups;
  if (halves.length === 2) {
    const missing = 8 - left.length - right.length;
    if (missing < 1) return null;
    groups = [...left, ...Array(missing).fill("0"), ...right];
  } else {
    if (left.length !== 8) return null;
    groups = left;
  }
  let value = 0n;
  for (const group of groups) {
    if (!/^[0-9a-f]{1,4}$/.test(group)) return null;
    value = (value << 16n) | BigInt(parseInt(group, 16));
  }
  return value;
}

function inIpv6Prefix(ip, prefix, bits) {
  const value = ipv6ToBigInt(ip);
  const base = ipv6ToBigInt(prefix);
  if (value === null || base === null) return false;
  const shift = BigInt(128 - bits);
  return value >> shift === base >> shift;
}

function isBlockedIpv6(raw) {
  let ip = raw.toLowerCase().split("%")[0];
  try {
    // Canonicalize uncompressed and mapped spellings before the prefix checks.
    ip = new URL(`http://[${ip}]/`).hostname.replace(/^\[|\]$/g, "");
  } catch {
    // Not a URL-parseable literal; the checks below still run on the raw text.
  }
  if (ip === "::1" || ip === "::") return true;
  // WHATWG URL rewrites [::ffff:127.0.0.1] to [::ffff:7f00:1], so the mapped
  // IPv4 address must be decoded from hex as well as from dotted form.  This
  // was a real bypass: isBlockedIp("::ffff:127.0.0.1") said blocked, while
  // isPublicRequestUrl("http://[::ffff:127.0.0.1]/") said allowed.
  if (ip.startsWith("::ffff:")) {
    const tail = ip.slice("::ffff:".length);
    const dotted = tail.match(/^(\d+\.\d+\.\d+\.\d+)$/);
    if (dotted) return isBlockedIpv4(dotted[1]);
    const hex = tail.match(/^([0-9a-f]{1,4}):([0-9a-f]{1,4})$/);
    if (hex) {
      const hi = parseInt(hex[1], 16);
      const lo = parseInt(hex[2], 16);
      return isBlockedIpv4(`${hi >>> 8}.${hi & 255}.${lo >>> 8}.${lo & 255}`);
    }
  }
  // IPv4-compatible (deprecated) and any other ::/96 form are not routable
  // public addresses; refuse the whole compressed :: block.
  if (ip.startsWith("::")) return true;
  // Prefix comparisons use the 128-bit numeric value so canonical
  // compression such as 2001::1 cannot evade 2001::/23.
  if (inIpv6Prefix(ip, "2001::", 23)) return true; // IETF protocol assignments (Teredo, benchmarking, ORCHID)
  if (inIpv6Prefix(ip, "2001:db8::", 32)) return true;
  if (inIpv6Prefix(ip, "2002::", 16)) return true; // 6to4
  if (inIpv6Prefix(ip, "3fff::", 20)) return true; // documentation
  if (inIpv6Prefix(ip, "4000::", 3)) return true; // reserved / unallocated
  if (inIpv6Prefix(ip, "100::", 64)) return true; // discard-only
  if (inIpv6Prefix(ip, "100:0:0:1::", 64)) return true; // dummy IPv6 prefix (IANA, 2025-04)
  if (inIpv6Prefix(ip, "fc00::", 7)) return true;
  if (inIpv6Prefix(ip, "fec0::", 10)) return true; // site-local
  if (inIpv6Prefix(ip, "fe80::", 10)) return true;
  if (inIpv6Prefix(ip, "ff00::", 8)) return true;
  if (inIpv6Prefix(ip, "64:ff9b::", 96)) return true; // NAT64 well-known prefix
  if (inIpv6Prefix(ip, "64:ff9b:1::", 48)) return true; // local-use NAT64
  return false;
}

function isBlockedIp(ip) {
  if (net.isIPv4(ip)) return isBlockedIpv4(ip);
  if (net.isIPv6(ip)) return isBlockedIpv6(ip);
  return false;
}

function isLocalName(host) {
  const name = host.replace(/\.$/, "").toLowerCase();
  return (
    name === "localhost" ||
    name.endsWith(".localhost") ||
    name.endsWith(".local") ||
    name.endsWith(".internal") ||
    name === "metadata.google.internal"
  );
}

async function resolveHost(host, options = {}) {
  const now = Date.now();
  const hit = dnsCache.get(host);
  if (hit && hit.until > now) return hit.addresses;
  const lookup = async () => {
    const addresses = [];
    try {
      for (const entry of await dns.lookup(host, { all: true })) {
        addresses.push(entry.address);
      }
    } catch (error) {
      // Fail closed and remember the failure briefly: a hostile page must not
      // be able to force a fresh lookup for every request.
      rememberDns(host, { addresses: null, until: Date.now() + DNS_NEGATIVE_TTL_MS });
      return null;
    }
    if (!addresses.length) {
      rememberDns(host, { addresses: null, until: Date.now() + DNS_NEGATIVE_TTL_MS });
      return null;
    }
    rememberDns(host, { addresses, until: Date.now() + DNS_TTL_MS });
    return addresses;
  };
  const limiter = options.limiter || DEFAULT_DNS_LIMITER;
  return await limiter.resolve(host, 0, lookup, {
    timeoutMs: options.timeoutMs || DEFAULT_DNS_TIMEOUT_MS,
    isClosed: options.isClosed,
  });
}

function resolveAllowPrivate(options = {}) {
  const allow =
    options.allowPrivate === undefined
      ? allowPrivateEnabled()
      : parseAllowPrivate(options.allowPrivate);
  if (allow && strictIsolation()) {
    throw new Error(
      "WEB_FORAGER_STRICT_ISOLATION=1 conflicts with allow_private: " +
        "strict isolation requires public-address checks and DNS pinning",
    );
  }
  return allow;
}

/** True when the URL is http(s) and points at a public address. */
async function isPublicRequestUrl(rawUrl, options = {}) {
  const allow = resolveAllowPrivate(options);
  if (allow) return true;
  let parsed;
  try {
    parsed = new URL(String(rawUrl));
  } catch (error) {
    return false;
  }
  if (!/^https?:$/.test(parsed.protocol)) return true; // data:, blob:, about:
  const host = parsed.hostname.replace(/^\[|\]$/g, "");
  if (!host) return false;
  if (isLocalName(host)) return false;
  if (net.isIP(host)) return !isBlockedIp(host);
  let addresses;
  try {
    addresses = await resolveHost(host, {
      limiter: options.limiter,
      timeoutMs: options.timeoutMs,
    });
  } catch (error) {
    return false;
  }
  if (!addresses) return false;
  return !addresses.some((address) => isBlockedIp(address));
}

/**
 * The IP a browser connection should use, after checking every answer.
 * Returns null when the name is local, private or unresolvable.  `allowPrivate`
 * returns the host unchanged for an explicitly authorised intranet target.
 */
async function resolvePublicAddress(host, port = 443, options = {}) {
  const allow = resolveAllowPrivate(options);
  const name = String(host || "").replace(/^\[|\]$/g, "");
  if (!name) return null;
  if (allow) return name;
  if (isLocalName(name)) return null;
  if (net.isIP(name)) return isBlockedIp(name) ? null : name;
  const addresses = await resolveHost(name, {
    limiter: options.limiter,
    timeoutMs: options.timeoutMs,
    isClosed: options.isClosed,
  });
  if (!addresses) return null;
  for (const address of addresses) {
    if (isBlockedIp(address)) return null;
  }
  return addresses[0] || null;
}

/** Navigation entry point: throws an ActorError instead of returning a boolean. */
async function assertPublicUrl(rawUrl, options = {}) {  let parsed;
  try {
    parsed = new URL(String(rawUrl));
  } catch (error) {
    throw new ActorError("unsafe_url", `invalid URL: ${rawUrl}`, "pass an absolute http(s) URL");
  }
  if (!/^https?:$/.test(parsed.protocol)) {
    throw new ActorError(
      "unsafe_url",
      `refusing non-http(s) URL: ${parsed.protocol}`,
      "only http and https pages are opened",
    );
  }
  const allow = resolveAllowPrivate(options);
  if (allow) return;
  if (
    !(await isPublicRequestUrl(rawUrl, {
      allowPrivate: false,
      limiter: options.limiter,
      timeoutMs: options.timeoutMs,
    }))
  ) {
    throw new ActorError(
      "unsafe_url",
      `refusing ${parsed.hostname}: loopback, private, link-local and metadata addresses are blocked`,
      "use --allow-private only for a target you control; it is off by default",
    );
  }
}

module.exports = {
  assertPublicUrl,
  isPublicRequestUrl,
  resolvePublicAddress,
  isBlockedIp,
  isLocalName,
  resolveAllowPrivate,
};
