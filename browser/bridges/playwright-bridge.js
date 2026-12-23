#!/usr/bin/env node
"use strict";

// Optional reference bridge for web-forager-browser.
//
// web-forager-browser itself has no runtime dependencies. This file only works when
// `playwright` is installed next to it (or globally resolvable). Modes:
//
//   node bridges/playwright-bridge.js                      fresh chromium
//   WEB_FORAGER_BROWSER_HEADFUL=1 node bridges/playwright-bridge.js  visible window
//   WEB_FORAGER_BROWSER_PROFILE=/path/to/profile node bridges/...    persistent profile
//   WEB_FORAGER_BROWSER_CDP=http://127.0.0.1:9222 node bridges/...   attach to your browser
//
// Protocol: one JSON-RPC 2.0 request per line on stdin, one response per line
// on stdout. Methods: goto, snapshot, click, scroll, screenshot, tabs, observe.

const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { startPinningProxy } = require("../lib/pinning-proxy");
const { restrictPath, findForeignAces, auditProfileAcl } = require("../lib/permissions");
const { boundedRouteFetch, createByteBudget } = require("../lib/route-fetch");
const {
  DEFAULT_DNS_INFLIGHT,
  DEFAULT_MAX_ACTIVE,
  allowPrivateEnabled,
  assertNoStrictIsolationConflict,
  browserAllowedMethods,
  browserAllowedPorts,
  browserCookiePolicy,
  createNetworkLimiter,
  strictIsolation,
} = require("../lib/network-policy");
let playwright;
try {
  playwright = require("playwright");
} catch (error) {
  const message =
    "playwright-bridge: playwright is not installed.\n" +
    "Install it with `npm i playwright && npx playwright install chromium`, " +
    "or point WEB_FORAGER_BRIDGE at your own bridge implementing the same protocol.\n";
  if (require.main === module) {
    process.stderr.write(message);
    process.exit(3);
  }
  playwright = null;
}

// Every request the page makes — the document itself and each subresource —
// is checked by the streaming route guard below, which resolves and pins the
// public address itself before connecting.

const SNAPSHOT_SCRIPT = () => {
  const nodes = [];
  let seq = 0;
  const visible = (el) => {
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return rect.width > 1 && rect.height > 1 && style.visibility !== "hidden" && style.display !== "none";
  };
  const push = (role, el) => {
    if (!el || !visible(el)) return;
    const name = (el.getAttribute("aria-label") || el.innerText || el.textContent || "")
      .replace(/\s+/g, " ")
      .trim()
      .slice(0, 300);
    if (!name) return;
    const id = String(++seq);
    el.setAttribute("data-web-forager-browser-id", id);
    const node = { role, name, locator: `[data-web-forager-browser-id="${id}"]` };
    if (el.tagName === "A") node.href = el.href || "";
    nodes.push(node);
  };
  const scope = document.body || document.documentElement;
  // WeChat renders the whole article inside #js_content. Hand it over as one
  // node so the caller does not have to reassemble paragraph fragments; kept
  // to WeChat so link/card detection on other sites is unchanged.
  const pushContent = (el) => {
    if (!el || !visible(el)) return;
    const text = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
    if (text.length < 80) return;
    const id = String(++seq);
    el.setAttribute("data-web-forager-browser-id", id);
    nodes.push({
      role: "content",
      name: text.slice(0, 20000),
      locator: `[data-web-forager-browser-id="${id}"]`,
    });
  };
  if (/(^|\.)weixin\.qq\.com$/i.test(location.hostname)) {
    pushContent(document.querySelector("#js_content"));
  }
  for (const el of scope.querySelectorAll("h1,h2,h3,h4")) push("heading", el);
  for (const el of scope.querySelectorAll("a[href]")) push("link", el);
  for (const el of scope.querySelectorAll("button,[role=button]")) push("button", el);
  for (const el of scope.querySelectorAll("p,li,span,div")) {
    if (el.children.length === 0 && (el.textContent || "").trim().length > 4) push("text", el);
  }
  return { url: location.href, title: document.title, nodes: nodes.slice(0, 800) };
};

let browser = null;
let context = null;
let startFailure = null;
let proxyHandle = null;

async function getPage() {
  if (!context) throw new Error("no page: call goto first");
  const pages = context.pages();
  return pages.length ? pages[pages.length - 1] : context.newPage();
}

const DEFAULT_PROFILE = path.join(os.homedir(), ".web-forager", "browser", "profile");
// Sites fingerprint the default automation flags; drop the loudest one and
// keep navigator.webdriver from being set where the browser allows it.
const LAUNCH_ARGS = [
  "--disable-blink-features=AutomationControlled",
  // WebTransport (QUIC) is not visible to route() or routeWebSocket(); a
  // reader does not need it, so the launched browser disables it.
  "--disable-webtransport",
  "--disable-features=WebTransport",
  // WebRTC must not open non-proxied UDP around the egress proxy.
  "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
];
const LAUNCH_OPTIONS = {
  ignoreDefaultArgs: ["--enable-automation"],
  args: LAUNCH_ARGS,
  viewport: { width: 1280, height: 900 },
};

function launchOptions(proxyPort) {
  const args = [...LAUNCH_ARGS, "--proxy-bypass-list=<-loopback>"];
  if (proxyPort) {
    args.push("--disable-quic");
  }
  return { ...LAUNCH_OPTIONS, args };
}

function allowedProxyPorts() {
  return ROUTE_ALLOWED_PORTS;
}

function profilePath() {
  const configured = (process.env.WEB_FORAGER_BROWSER_PROFILE || "").trim();
  if (["off", "0", "false", "none"].includes(configured.toLowerCase())) return "";
  return path.resolve(configured || DEFAULT_PROFILE);
}

const DEFAULT_ROUTE_BODY_LIMIT = 32 * 1024 * 1024;
const DEFAULT_ROUTE_REQUEST_LIMIT = 1024 * 1024;

// An invalid setting is not "no limit": it is a configuration error and the
// bridge refuses to start instead of silently disabling the cap.
function resolvePositiveLimit(raw, fallback) {
  if (raw === undefined || raw === null || String(raw).trim() === "") {
    return fallback;
  }
  const value = Number(raw);
  if (!Number.isFinite(value) || value <= 0) return null;
  return Math.floor(value);
}

function resolveRouteBodyLimit(raw) {
  return resolvePositiveLimit(raw, DEFAULT_ROUTE_BODY_LIMIT);
}

const ROUTE_BODY_LIMIT = resolveRouteBodyLimit(
  process.env.WEB_FORAGER_BROWSER_MAX_BYTES,
);
const ROUTE_REQUEST_LIMIT = resolvePositiveLimit(
  process.env.WEB_FORAGER_BROWSER_MAX_REQUEST_BYTES,
  DEFAULT_ROUTE_REQUEST_LIMIT,
);
const ROUTE_ALLOWED_PORTS = browserAllowedPorts();
const ROUTE_ALLOWED_METHODS = browserAllowedMethods();
const ROUTE_COOKIE_POLICY = browserCookiePolicy();
const ROUTE_MAX_ACTIVE = resolvePositiveLimit(
  process.env.WEB_FORAGER_BROWSER_MAX_ACTIVE,
  DEFAULT_MAX_ACTIVE,
);
const ROUTE_DNS_INFLIGHT = resolvePositiveLimit(
  process.env.WEB_FORAGER_BROWSER_DNS_INFLIGHT,
  DEFAULT_DNS_INFLIGHT,
);

function routeBodyAllowed(length) {
  if (ROUTE_BODY_LIMIT === null) return false;
  return Number.isFinite(length) && length >= 0 && length <= ROUTE_BODY_LIMIT;
}

async function installNetGuard(active, limiter) {
  if (ROUTE_BODY_LIMIT === null) {
    throw new Error(
      "WEB_FORAGER_BROWSER_MAX_BYTES must be a positive number of bytes",
    );
  }
  if (ROUTE_REQUEST_LIMIT === null) {
    throw new Error(
      "WEB_FORAGER_BROWSER_MAX_REQUEST_BYTES must be a positive number of bytes",
    );
  }
  if (ROUTE_ALLOWED_PORTS === null) {
    throw new Error(
      "WEB_FORAGER_BROWSER_ALLOWED_PORTS must be a comma-separated list of " +
        "valid ports (1-65535)",
    );
  }
  if (ROUTE_ALLOWED_METHODS === null) {
    throw new Error(
      "WEB_FORAGER_BROWSER_ALLOW_METHODS must be a comma-separated list of " +
        "known HTTP methods (GET, HEAD, POST, PUT, PATCH, DELETE, OPTIONS)",
    );
  }
  if (ROUTE_COOKIE_POLICY === null) {
    throw new Error(
      "WEB_FORAGER_BROWSER_COOKIE_POLICY must be forward or strip",
    );
  }
  if (ROUTE_MAX_ACTIVE === null || ROUTE_DNS_INFLIGHT === null) {
    throw new Error(
      "WEB_FORAGER_BROWSER_MAX_ACTIVE and WEB_FORAGER_BROWSER_DNS_INFLIGHT " +
        "must be positive integers",
    );
  }
  const networkLimiter =
    limiter ||
    createNetworkLimiter({
      maxActive: DEFAULT_MAX_ACTIVE,
      dnsInflightMax: DEFAULT_DNS_INFLIGHT,
    });
  const allowedPorts = allowedProxyPorts();
  // In-flight decoded bodies share a budget. Each response reserves its
  // streaming chunks plus the contiguous Buffer.concat copy; route.fulfill
  // reserves one further copy while Playwright serializes it. Three times the
  // per-response limit therefore covers the live JS copies of one maximum-size
  // response; Chromium's own process memory is an OS/container budget.
  const routeBudget = createByteBudget(ROUTE_BODY_LIMIT * 3);
  await active.route("**/*", async (route) => {
    const request = route.request();
    const url = request.url();
    if (!/^https?:/i.test(url)) return route.continue();
    const method = String(request.method() || "GET").toUpperCase();
    if (!ROUTE_ALLOWED_METHODS.has(method)) {
      return route.abort("blockedbyclient");
    }
    let requestHeaders = {};
    let requestBody = null;
    try {
      if (ROUTE_COOKIE_POLICY === "forward") {
        // Full headers include Cookie and other network-stack headers that
        // request.headers() omits.  The bridge holds them transiently and
        // never logs them; strip mode below keeps them out of the Node layer.
        requestHeaders =
          typeof request.allHeaders === "function"
            ? await request.allHeaders()
            : request.headers();
      } else {
        requestHeaders = request.headers();
        delete requestHeaders.cookie;
      }
      if (method !== "GET" && method !== "HEAD") {
        // Avoid touching the body for GET/HEAD entirely: postDataBuffer()
        // copies the request body out of the browser process.  Playwright has
        // no streaming request-body API on a route, so reject a declared
        // Content-Length before copying and then enforce the same cap on the
        // returned Buffer.  The returned Buffer is reused, not copied again.
        const declared = Number(requestHeaders["content-length"] || 0);
        if (Number.isFinite(declared) && declared > ROUTE_REQUEST_LIMIT) {
          return route.abort("blockedbyclient");
        }
        requestBody = request.postDataBuffer();
        if (requestBody && requestBody.length > ROUTE_REQUEST_LIMIT) {
          return route.abort("blockedbyclient");
        }
      }
    } catch {
      return route.abort("blockedbyclient");
    }
    let fetched = null;
    let fulfillReserved = 0;
    try {
      // Fetch with redirects not followed: the browser's follow-up is a new
      // request, so this handler checks the next hop too.  The helper pins
      // the checked address, bounds headers/body/total time, enforces the
      // decoded byte limit while streaming and shares the proxy's target-port,
      // method, active-request and DNS policy.
      fetched = await boundedRouteFetch(url, {
        method,
        headers: requestHeaders,
        body: requestBody,
        limit: ROUTE_BODY_LIMIT,
        maxRequestBytes: ROUTE_REQUEST_LIMIT,
        allowedPorts,
        allowedMethods: ROUTE_ALLOWED_METHODS,
        limiter: networkLimiter,
        budget: routeBudget,
      });
      if (ROUTE_COOKIE_POLICY === "strip") {
        // Drop Set-Cookie before fulfill so the opted-out policy does not
        // write session state back through the Node route handler either.
        const filtered = {};
        for (const [key, value] of Object.entries(fetched.headers || {})) {
          if (key.toLowerCase() === "set-cookie") continue;
          filtered[key] = value;
        }
        fetched.headers = filtered;
      }
      if (fetched.body.length) {
        if (!routeBudget.reserve(fetched.body.length)) {
          throw new Error("route fulfillment byte budget is exhausted");
        }
        fulfillReserved = fetched.body.length;
      }
      await route.fulfill({
        status: fetched.status,
        headers: fetched.headers,
        body: fetched.body,
      });
    } catch (error) {
      await route.abort("blockedbyclient");
    } finally {
      if (fulfillReserved) routeBudget.release(fulfillReserved);
      if (fetched) fetched.release();
    }
  });
  // `route("**/*")` sees HTTP(S) requests only.  A WebSocket is a separate
  // network channel and needs its own route; a reader does not need one, so
  // every connection is closed rather than handed to the page.
  if (typeof active.routeWebSocket !== "function") {
    throw new Error(
      "Playwright 1.48 or newer is required for WebSocket isolation; " +
        "the private-address guard cannot run without it",
    );
  }
  await active.routeWebSocket(/.*/, (ws) => {
    ws.close({ code: 1008, reason: "blocked by web-forager" });
  });
}

async function start() {
  if (startFailure) throw startFailure;
  if (context) return;
  const storageState = process.env.WEB_FORAGER_STORAGE_STATE || undefined;
  const strict = strictIsolation();
  const networkLimiter = createNetworkLimiter({
    maxActive: ROUTE_MAX_ACTIVE === null ? DEFAULT_MAX_ACTIVE : ROUTE_MAX_ACTIVE,
    dnsInflightMax:
      ROUTE_DNS_INFLIGHT === null ? DEFAULT_DNS_INFLIGHT : ROUTE_DNS_INFLIGHT,
  });
  let candidateContext = null;
  let candidateBrowser = null;
  let closeContextOnFailure = false;
  try {
    assertNoStrictIsolationConflict(process.env);
    if (ROUTE_BODY_LIMIT === null) {
      throw new Error(
        "WEB_FORAGER_BROWSER_MAX_BYTES must be a positive number of bytes",
      );
    }
    if (ROUTE_REQUEST_LIMIT === null) {
      throw new Error(
        "WEB_FORAGER_BROWSER_MAX_REQUEST_BYTES must be a positive number of bytes",
      );
    }
    if (ROUTE_ALLOWED_PORTS === null) {
      throw new Error(
        "WEB_FORAGER_BROWSER_ALLOWED_PORTS must be a comma-separated list of " +
          "valid ports (1-65535)",
      );
    }
    if (ROUTE_ALLOWED_METHODS === null) {
      throw new Error(
        "WEB_FORAGER_BROWSER_ALLOW_METHODS must be a comma-separated list of " +
          "known HTTP methods",
      );
    }
    if (ROUTE_COOKIE_POLICY === null) {
      throw new Error(
        "WEB_FORAGER_BROWSER_COOKIE_POLICY must be forward or strip",
      );
    }
    if (ROUTE_MAX_ACTIVE === null || ROUTE_DNS_INFLIGHT === null) {
      throw new Error(
        "WEB_FORAGER_BROWSER_MAX_ACTIVE and WEB_FORAGER_BROWSER_DNS_INFLIGHT " +
          "must be positive integers",
      );
    }
    if (process.env.WEB_FORAGER_BROWSER_CDP) {
      if (strict) {
        throw new Error(
          "CDP attach is disabled by WEB_FORAGER_STRICT_ISOLATION=1 or " +
            "WEB_FORAGER_BROWSER_STRICT_ISOLATION=1: an existing browser " +
            "cannot be pinned or given launch flags",
        );
      }
      if (process.env.WEB_FORAGER_BROWSER_ALLOW_UNSAFE_CDP !== "1") {
        throw new Error(
          "CDP attach is not a private-network boundary: existing service " +
            "workers, WebSockets and WebTransport cannot be retroactively " +
            "controlled. Set WEB_FORAGER_BROWSER_ALLOW_UNSAFE_CDP=1 only when " +
            "the browser's egress is restricted at the OS/container layer.",
        );
      }
      candidateBrowser = await playwright.chromium.connectOverCDP(
        process.env.WEB_FORAGER_BROWSER_CDP,
      );
      candidateContext =
        candidateBrowser.contexts()[0] ||
        (await candidateBrowser.newContext({ serviceWorkers: "block" }));
      if (candidateContext.serviceWorkers().length) {
        throw new Error(
          "the attached CDP context already has service workers, which bypass " +
            "request routing; use a clean profile instead",
        );
      }
    } else {
      const proxyToken = crypto.randomBytes(16).toString("hex");
      proxyHandle = await startPinningProxy({
        allowPrivate: allowPrivateEnabled(),
        token: proxyToken,
        allowedPorts: allowedProxyPorts(),
        limiter: networkLimiter,
      });
      const proxy = {
        server: `http://127.0.0.1:${proxyHandle.port}`,
        username: "wf",
        password: proxyToken,
        bypass: "<-loopback>",
      };
      const headless = process.env.WEB_FORAGER_BROWSER_HEADFUL !== "1";
      // A fresh context per run has no cookies, and Bilibili, Sogou and Zhihu
      // turn that into a risk-control page immediately. The profile persists by
      // default; WEB_FORAGER_BROWSER_PROFILE=off gives the old throwaway browser.
      const profile = profilePath();
      if (profile) {
        const profileExisted = fs.existsSync(profile);
        fs.mkdirSync(profile, { recursive: true, mode: 0o700 });
        if (!restrictPath(profile, { directory: true })) {
          if (
            strict ||
            process.env.WEB_FORAGER_BROWSER_ALLOW_UNRESTRICTED_PROFILE !== "1"
          ) {
            throw new Error(
              "could not restrict the browser profile permissions; set " +
                "WEB_FORAGER_BROWSER_ALLOW_UNRESTRICTED_PROFILE=1 only on a " +
                "volume that cannot carry a DACL (ignored under strict isolation)",
            );
          }
          process.stderr.write(
            "playwright-bridge: browser profile permissions were not restricted\n",
          );
        }
        // A reused profile may still grant another local identity through an
        // explicit ACE that `icacls /grant:r` does not remove. Audit the whole
        // tree by default (the walk skips reparse points); strict isolation
        // also audits a brand-new profile before it is launched and overrides
        // every unsafe-profile opt-out.
        if (profileExisted || strict) {
          const foreign = auditProfileAcl(profile);
          if (foreign.length) {
            if (
              !strict &&
              process.env.WEB_FORAGER_BROWSER_ALLOW_UNSAFE_PROFILE === "1"
            ) {
              process.stderr.write(
                "playwright-bridge: reusing a profile with another identity's ACLs\n",
              );
            } else {
              throw new Error(
                "the browser profile has ACLs for another identity: " +
                  foreign.slice(0, 3).join(", ") +
                  "; set WEB_FORAGER_BROWSER_ALLOW_UNSAFE_PROFILE=1 only if " +
                  "you trust every identity listed (refused under strict isolation)",
              );
            }
          }
        }
        candidateContext = await playwright.chromium.launchPersistentContext(profile, {
          headless,
          serviceWorkers: "block",
          proxy,
          ...(storageState ? { storageState } : {}),
          ...launchOptions(proxyHandle.port),
        });
        closeContextOnFailure = true;
      } else {
        candidateBrowser = await playwright.chromium.launch({
          headless,
          ...launchOptions(proxyHandle.port),
        });
        candidateContext = await candidateBrowser.newContext({
          viewport: { width: 1280, height: 900 },
          serviceWorkers: "block",
          proxy,
          ...(storageState ? { storageState } : {}),
        });
      }
    }
    await installNetGuard(candidateContext, networkLimiter);
  } catch (error) {
    // Never publish a context whose guard did not install: a later RPC would
    // see `context` and skip the guard entirely.
    startFailure = error;
    if (closeContextOnFailure && candidateContext) {
      try {
        await candidateContext.close();
      } catch {
        // The launch already failed; there is nothing left to close.
      }
    }
    if (candidateBrowser) {
      try {
        await candidateBrowser.close();
      } catch {
        // A CDP connection that is already gone needs no close.
      }
    }
    if (proxyHandle) {
      try {
        await proxyHandle.close();
      } catch {
        // The proxy may share the failed launch's fate.
      }
      proxyHandle = null;
    }
    context = null;
    browser = null;
    throw error;
  }
  context = candidateContext;
  browser = candidateBrowser;
}

const SETTLE_MS = 500;

function navigableUrl(raw) {
  let parsed;
  try {
    parsed = new URL(String(raw || ""));
  } catch {
    throw new Error("invalid navigation URL");
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error(
      `refusing a ${parsed.protocol} navigation; the bridge only opens http(s)`,
    );
  }
  return parsed.href;
}

async function goto(params) {
  // The bridge is the last boundary: a caller that bypasses the playbook must
  // still not turn it into a file:// reader or a data: renderer.
  const target = navigableUrl(params.url);
  await start();
  const page = context.pages()[0] || (await context.newPage());
  await page.goto(target, { waitUntil: "domcontentloaded", timeout: 45000 });
  // domcontentloaded fires before the page's own redirects run; a login wall or
  // verification page then swaps the document out from under the next call.
  // Wait for the load event when it comes, then let the redirect settle.
  await page.waitForLoadState("load", { timeout: 5000 }).catch(() => {});
  await page.waitForTimeout(SETTLE_MS);
  const title = await page.title().catch(() => "");
  return { url: page.url(), title };
}

async function snapshot() {
  const page = await getPage();
  try {
    return await page.evaluate(SNAPSHOT_SCRIPT);
  } catch (error) {
    const message = String(error && error.message ? error.message : error);
    if (!/context was destroyed|navigat|target closed|frame was detached/i.test(message)) throw error;
    // The document changed after goto: wait for the new one and read it once
    // more, reporting where the page actually ended up if that also fails.
    await page.waitForTimeout(2000);
    try {
      return await page.evaluate(SNAPSHOT_SCRIPT);
    } catch (retryError) {
      const url = page.url();
      const wrapped = new Error(
        `snapshot failed after a redirect (page is at ${url}): ${retryError.message || retryError}`,
      );
      wrapped.url = url;
      throw wrapped;
    }
  }
}

function locate(page, locator) {
  const value = String(locator || "");
  if (/^[.#[\]]/.test(value) || value.includes("[data-web-forager-browser-id")) return page.locator(value).first();
  return page.getByText(value, { exact: false }).first();
}

async function click(params) {
  const page = await getPage();
  await locate(page, params.locator).click({ timeout: 15000 });
  return { ok: true, url: page.url() };
}

async function scroll(params) {
  const page = await getPage();
  await page.mouse.wheel(0, Number(params.dy || 600));
  await page.waitForTimeout(400);
  return { ok: true };
}

async function screenshot() {
  const page = await getPage();
  const dir = path.join(os.homedir(), ".web-forager/browser", "screenshots");
  fs.mkdirSync(dir, { recursive: true });
  if (!restrictPath(dir, { directory: true })) {
    throw new Error("could not restrict the screenshot directory permissions");
  }
  const file = path.join(dir, `${Date.now()}-${crypto.randomBytes(4).toString("hex")}.png`);
  // Create and restrict before the image exists. A screenshot can contain
  // page text; letting Playwright write a fresh path first would leave a
  // window in which the file has default permissions.
  fs.writeFileSync(file, "", { mode: 0o600, flag: "wx" });
  if (!restrictPath(file, { exact: true })) {
    try {
      fs.rmSync(file, { force: true });
    } catch {
      // The directory is already restricted; the error below is the report.
    }
    throw new Error("could not restrict the screenshot permissions");
  }
  await page.screenshot({ path: file, fullPage: false });
  if (!restrictPath(file, { exact: true })) {
    try {
      fs.rmSync(file, { force: true });
    } catch {
      // The file is still covered by the failed permission report.
    }
    throw new Error("could not restrict the screenshot permissions");
  }
  return { path: file };
}

async function currentUrl() {
  if (!context) return { url: "" };
  const page = await getPage();
  return { url: page.url(), title: await page.title().catch(() => "") };
}

async function tabs() {
  if (!context) return { tabs: [] };
  const pages = context.pages();
  const out = [];
  for (const page of pages) out.push({ url: page.url(), title: await page.title() });
  return { tabs: out };
}

function stamp(seconds) {
  const total = Math.max(0, Math.floor(seconds));
  const minutes = String(Math.floor(total / 60)).padStart(2, "0");
  const rest = String(total % 60).padStart(2, "0");
  return `${minutes}:${rest}`;
}

async function observeDanmaku(page, ms) {
  const seen = new Set();
  const entries = [];
  const deadline = Date.now() + ms;
  while (Date.now() < deadline) {
    const batch = await page.evaluate(() => {
      const video = document.querySelector("video");
      const time = video && Number.isFinite(video.currentTime) ? video.currentTime : 0;
      const nodes = Array.from(
        document.querySelectorAll('[class*="danmaku"], [class*="danmaku-item"], [class*="bili-danmaku"]'),
      );
      const texts = nodes.map((el) => (el.textContent || "").replace(/\s+/g, " ").trim()).filter(Boolean);
      return { time, texts };
    });
    for (const text of batch.texts) {
      const key = text.slice(0, 120);
      if (seen.has(key)) continue;
      seen.add(key);
      entries.push({ time: stamp(batch.time), text: key });
    }
    await page.waitForTimeout(300);
  }
  return { topic: "danmaku", entries: entries.slice(0, 500) };
}

async function observeNetwork(page, ms) {
  const events = [];
  const listener = (response) => {
    if (events.length >= 300) return;
    const request = response.request();
    events.push({
      url: response.url(),
      status: response.status(),
      method: request.method(),
      resource_type: request.resourceType(),
      content_type: (response.headers() || {})["content-type"] || "",
    });
  };
  page.on("response", listener);
  try {
    await page.waitForTimeout(ms);
  } finally {
    page.off("response", listener);
  }
  return { topic: "network", events };
}

async function observe(params) {
  const page = await getPage();
  const topic = String(params.topic || "danmaku");
  const ms = Math.min(Math.max(Number(params.ms || 3000), 0), 60000);
  if (topic === "network") return observeNetwork(page, ms);
  return observeDanmaku(page, ms);
}

// Declare what this bridge actually implements, so web-forager-browser never
// assumes a capability the bridge cannot serve.
function describe() {
  return {
    protocol: 1,
    capabilities: { loginState: true, screenshot: true, cua: true, observe: true },
    modes: {
      headful: process.env.WEB_FORAGER_BROWSER_HEADFUL === "1",
      profile: Boolean(process.env.WEB_FORAGER_BROWSER_PROFILE),
      cdp: Boolean(process.env.WEB_FORAGER_BROWSER_CDP),
    },
  };
}

async function storageState(params) {
  await start();
  const target = params.path ? String(params.path) : "";
  if (params.returnData) {
    // The caller opened a 0600 descriptor and writes the JSON itself, so the
    // credentials are never reopened by path after creation.
    const state = await context.storageState();
    return {
      saved: true,
      state,
      cookies: Array.isArray(state.cookies) ? state.cookies.length : 0,
      origins: Array.isArray(state.origins) ? state.origins.length : 0,
    };
  }
  const state = await context.storageState(target ? { path: target } : {});
  // Never return the cookie values themselves; the caller only needs to know
  // that the file was written.
  return {
    saved: Boolean(target),
    path: target,
    cookies: Array.isArray(state.cookies) ? state.cookies.length : 0,
    origins: Array.isArray(state.origins) ? state.origins.length : 0,
  };
}

const METHODS = { describe, goto, snapshot, click, scroll, screenshot, tabs, url: currentUrl, observe, storage_state: storageState };

function send(message) {
  process.stdout.write(`${JSON.stringify(message)}\n`);
}

async function run() {
  let buffer = "";
  process.stdin.setEncoding("utf8");
  for await (const chunk of process.stdin) {
    buffer += chunk;
    let newline = buffer.indexOf("\n");
    while (newline >= 0) {
      const line = buffer.slice(0, newline).trim();
      buffer = buffer.slice(newline + 1);
      newline = buffer.indexOf("\n");
      if (!line) continue;
      let message;
      try {
        message = JSON.parse(line);
      } catch {
        send({ jsonrpc: "2.0", id: null, error: { code: "protocol", message: "parse error" } });
        continue;
      }
      const handler = METHODS[message.method];
      if (!handler) {
        send({ jsonrpc: "2.0", id: message.id, error: { code: "protocol", message: `unknown method: ${message.method}` } });
        continue;
      }
      try {
        const result = await handler(message.params || {});
        send({ jsonrpc: "2.0", id: message.id, result });
      } catch (error) {
        send({ jsonrpc: "2.0", id: message.id, error: { code: "navigation", message: error.message } });
      }
    }
  }
  if (context) await context.close();
  if (browser) await browser.close();
  if (proxyHandle) {
    await proxyHandle.close();
    proxyHandle = null;
  }
}

if (require.main === module) {
  run().catch((error) => {
    process.stderr.write(`playwright-bridge: ${error.stack || error.message}\n`);
    process.exit(1);
  });
}

module.exports = {
  routeBodyAllowed,
  resolveRouteBodyLimit,
  resolvePositiveLimit,
  ROUTE_BODY_LIMIT,
  ROUTE_REQUEST_LIMIT,
  ROUTE_ALLOWED_PORTS,
  ROUTE_ALLOWED_METHODS,
  ROUTE_COOKIE_POLICY,
  ROUTE_MAX_ACTIVE,
  ROUTE_DNS_INFLIGHT,
};
