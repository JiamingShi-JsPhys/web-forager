"use strict";

// Shared egress policy for the browser bridge.  Both the local pinning proxy
// and the streaming route fetch enforce the same target-port allowlist and
// draw from one concurrency limiter, so a routed request cannot step around
// the policy that applies to Chromium's proxy traffic.

const DEFAULT_PORTS = Object.freeze([80, 443]);
const DEFAULT_MAX_ACTIVE = 64;
const DEFAULT_DNS_INFLIGHT = 16;
const DEFAULT_DNS_TIMEOUT_MS = 30_000;
const DEFAULT_ALLOWED_METHODS = Object.freeze(["GET", "HEAD"]);
const OPTIONAL_HTTP_METHODS = new Set([
  "GET",
  "HEAD",
  "POST",
  "PUT",
  "PATCH",
  "DELETE",
  "OPTIONS",
]);

function flagIsOne(env, name) {
  return String((env && env[name]) || "").trim() === "1";
}

// The Python side accepts 1/true/yes/on for WEB_FORAGER_ALLOW_PRIVATE; use
// exactly the same spelling on every browser path and never Boolean() a
// string (Boolean("false") would enable the opt-in).
function parseAllowPrivate(value) {
  if (value === true) return true;
  if (value === false || value === undefined || value === null) return false;
  return ["1", "true", "yes", "on"].includes(
    String(value).trim().toLowerCase(),
  );
}

function allowPrivateEnabled(env = process.env) {
  return parseAllowPrivate(env && env.WEB_FORAGER_ALLOW_PRIVATE);
}

// The global switch must win over every browser-specific escape hatch.  Keep
// accepting the browser-only name for existing deployments, but treat either
// variable as strict isolation.
function strictIsolation(env = process.env) {
  return (
    flagIsOne(env, "WEB_FORAGER_STRICT_ISOLATION") ||
    flagIsOne(env, "WEB_FORAGER_BROWSER_STRICT_ISOLATION")
  );
}

function assertNoStrictIsolationConflict(env = process.env) {
  if (strictIsolation(env) && allowPrivateEnabled(env)) {
    throw new Error(
      "WEB_FORAGER_STRICT_ISOLATION=1 conflicts with " +
        "WEB_FORAGER_ALLOW_PRIVATE=1: strict isolation requires " +
        "public-address checks and DNS pinning; unset allow-private or " +
        "disable strict isolation",
    );
  }
}

function parsePortList(raw, fallback = DEFAULT_PORTS) {
  const text = String(raw || "").trim();
  if (!text) return fallback.slice();
  const ports = [];
  for (const item of text.split(",")) {
    const token = item.trim();
    // Non-empty configuration is fail-closed: every entry must be a valid
    // port.  A partial/typo configuration must not silently fall back to the
    // defaults, which would change the operator's intended egress policy.
    if (!/^\d+$/.test(token)) return null;
    const port = Number(token);
    if (!Number.isInteger(port) || port < 1 || port > 65535) return null;
    ports.push(port);
  }
  if (!ports.length) return null;
  return Array.from(new Set(ports));
}

function browserAllowedPorts(env = process.env) {
  return parsePortList(env.WEB_FORAGER_BROWSER_ALLOWED_PORTS);
}

function normalizePortPolicy(allowedPorts) {
  if (allowedPorts === null) return null;
  if (allowedPorts instanceof Set) {
    return allowedPorts.size ? allowedPorts : new Set(DEFAULT_PORTS);
  }
  if (Array.isArray(allowedPorts)) {
    const ports = allowedPorts
      .map(Number)
      .filter((item) => Number.isInteger(item) && item > 0 && item < 65536);
    return new Set(ports.length ? ports : DEFAULT_PORTS);
  }
  return new Set(DEFAULT_PORTS);
}

function portAllowed(port, allowedPorts) {
  const policy = normalizePortPolicy(allowedPorts);
  if (policy === null) return true;
  return policy.has(Number(port));
}

function resolveAllowedMethods(raw) {
  if (raw === undefined || raw === null || String(raw).trim() === "") {
    return new Set(DEFAULT_ALLOWED_METHODS);
  }
  const tokens = String(raw)
    .split(",")
    .map((item) => item.trim().toUpperCase())
    .filter(Boolean);
  if (!tokens.length) return null;
  const methods = new Set(DEFAULT_ALLOWED_METHODS);
  for (const token of tokens) {
    if (!OPTIONAL_HTTP_METHODS.has(token)) return null;
    methods.add(token);
  }
  return methods;
}

function browserAllowedMethods(env = process.env) {
  return resolveAllowedMethods(env.WEB_FORAGER_BROWSER_ALLOW_METHODS);
}

function resolveCookiePolicy(raw) {
  if (raw === undefined || raw === null || String(raw).trim() === "") {
    return "forward";
  }
  const value = String(raw).trim().toLowerCase();
  return value === "forward" || value === "strip" ? value : null;
}

function browserCookiePolicy(env = process.env) {
  return resolveCookiePolicy(env.WEB_FORAGER_BROWSER_COOKIE_POLICY);
}

function methodAllowed(method, allowedMethods) {
  const name = String(method || "GET").toUpperCase();
  if (allowedMethods === null || allowedMethods === undefined) {
    return DEFAULT_ALLOWED_METHODS.includes(name);
  }
  if (allowedMethods instanceof Set) return allowedMethods.has(name);
  if (Array.isArray(allowedMethods)) {
    return allowedMethods.map((item) => String(item).toUpperCase()).includes(name);
  }
  return DEFAULT_ALLOWED_METHODS.includes(name);
}

function positiveInt(value, fallback) {
  const number = Number(value);
  return Number.isInteger(number) && number > 0 ? number : fallback;
}

function positiveNumber(value, fallback) {
  const number = Number(value);
  return Number.isFinite(number) && number > 0 ? number : fallback;
}

// One limiter is shared by the pinning proxy and the route fetch.  It bounds
// active requests and in-flight DNS resolutions together, and coalesces
// identical in-flight lookups.  A lookup that times out keeps its slot until
// the underlying resolver settles because `dns.lookup` cannot be cancelled.
function createNetworkLimiter(options = {}) {
  const maxActive = positiveInt(options.maxActive, DEFAULT_MAX_ACTIVE);
  const dnsInflightMax = positiveInt(
    options.dnsInflightMax,
    DEFAULT_DNS_INFLIGHT,
  );
  const dnsTimeoutMs = positiveNumber(
    options.dnsTimeoutMs,
    DEFAULT_DNS_TIMEOUT_MS,
  );

  let active = 0;
  let dnsActive = 0;
  let activeRejected = 0;
  let dnsRejected = 0;
  let dnsTimedOut = 0;
  const dnsPending = new Map();

  function tryAcquireActive() {
    if (active >= maxActive) {
      activeRejected += 1;
      return null;
    }
    active += 1;
    let released = false;
    return () => {
      if (released) return;
      released = true;
      active = Math.max(0, active - 1);
    };
  }

  function resolve(host, port, resolveFn, resolveOptions = {}) {
    // DNS resolves a name, not a port; sharing by hostname coalesces the same
    // lookup across the proxy, route fetch and netguard callers.
    const key = String(host || "").toLowerCase();
    const existing = dnsPending.get(key);
    if (existing) return existing;
    if (dnsActive >= dnsInflightMax) {
      dnsRejected += 1;
      const error = new Error("dns inflight limit reached");
      error.code = "dns_inflight_limit";
      return Promise.reject(error);
    }
    dnsActive += 1;
    let released = false;
    const release = () => {
      if (released) return;
      released = true;
      dnsActive = Math.max(0, dnsActive - 1);
      dnsPending.delete(key);
    };
    const timeoutMs = positiveNumber(resolveOptions.timeoutMs, dnsTimeoutMs);
    const promise = new Promise((resolvePromise, rejectPromise) => {
      const timer = setTimeout(() => {
        dnsTimedOut += 1;
        const error = new Error("resolution timeout");
        error.code = "dns_timeout";
        rejectPromise(error);
      }, timeoutMs);
      // Keep this timer ref'd: DNS resolution happens before a socket exists,
      // so there may be no other active handle.  Unref'ing it lets a caller
      // exit with the promise still pending under Node's test runner/older
      // runtimes instead of observing the bounded timeout.
      Promise.resolve()
        .then(resolveFn)
        .then(
          (address) => {
            clearTimeout(timer);
            release();
            if (
              typeof resolveOptions.isClosed === "function" &&
              resolveOptions.isClosed()
            ) {
              const error = new Error("closed");
              error.code = "closed";
              rejectPromise(error);
              return;
            }
            resolvePromise(address);
          },
          (error) => {
            clearTimeout(timer);
            release();
            rejectPromise(error);
          },
        );
    });
    dnsPending.set(key, promise);
    return promise;
  }

  return {
    maxActive,
    dnsInflightMax,
    get active() {
      return active;
    },
    get dnsActive() {
      return dnsActive;
    },
    get activeRejected() {
      return activeRejected;
    },
    get dnsRejected() {
      return dnsRejected;
    },
    get dnsTimedOut() {
      return dnsTimedOut;
    },
    tryAcquireActive,
    resolve,
  };
}

module.exports = {
  DEFAULT_ALLOWED_METHODS,
  DEFAULT_DNS_INFLIGHT,
  DEFAULT_DNS_TIMEOUT_MS,
  DEFAULT_MAX_ACTIVE,
  DEFAULT_PORTS,
  allowPrivateEnabled,
  assertNoStrictIsolationConflict,
  browserAllowedMethods,
  browserAllowedPorts,
  browserCookiePolicy,
  createNetworkLimiter,
  methodAllowed,
  parseAllowPrivate,
  parsePortList,
  portAllowed,
  resolveAllowedMethods,
  resolveCookiePolicy,
  strictIsolation,
};
