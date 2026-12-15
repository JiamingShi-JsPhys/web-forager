"use strict";

// Bilibili's own search JSON, used before the result page is scraped.
//
// The page is a React app whose card markup changes without notice, and a
// screenshot-free snapshot of it yields "views + duration" instead of titles
// whenever the selectors drift. The public endpoint returns the same videos
// with stable fields, and it needs no login — only the `buvid3` cookie that any
// visit to the home page sets. Without that cookie the endpoint answers 412.

const https = require("node:https");
const net = require("node:net");
const { URL } = require("node:url");

const netguard = require("./netguard");

const UA =
  "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";
const HOME = "https://www.bilibili.com/";
const SEARCH = "https://api.bilibili.com/x/web-interface/search/type";

function disabled() {
  return String(process.env.WEB_FORAGER_BILI_API || "").toLowerCase() === "off";
}

function stripTags(value) {
  return String(value || "")
    .replace(/<[^>]*>/g, "")
    .replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/\s+/g, " ")
    .trim();
}

// A pinned GET: resolve once, check every answer and connect to that IP with
// the original Host/SNI. The Bili hosts are fixed, but a local rebinding
// resolver must not be able to point them at loopback or metadata.
async function pinnedRequest(rawUrl, headers = {}, redirects = 0) {
  const parsed = new URL(rawUrl);
  if (parsed.protocol !== "https:") {
    throw new Error(`unsupported scheme: ${parsed.protocol}`);
  }
  const port = Number(parsed.port || 443);
  const hostname = parsed.hostname.replace(/^\[|\]$/g, "");
  const address = await netguard.resolvePublicAddress(hostname, port);
  if (!address) throw new Error(`refusing private host: ${hostname}`);
  const options = {
    host: address,
    port,
    path: `${parsed.pathname || "/"}${parsed.search || ""}`,
    method: "GET",
    headers: { Host: parsed.host, ...headers },
    ...(net.isIP(hostname) ? {} : { servername: hostname }),
  };
  return new Promise((resolve, reject) => {
    const request = https.request(options, (response) => {
      const status = response.statusCode || 0;
      if (status >= 300 && status < 400 && response.headers.location) {
        response.resume();
        if (redirects >= 5) {
          reject(new Error("too many redirects"));
          return;
        }
        let next;
        try {
          next = new URL(response.headers.location, parsed);
        } catch {
          reject(new Error("invalid redirect"));
          return;
        }
        const nextHeaders = { ...headers };
        if (next.origin !== parsed.origin) delete nextHeaders.cookie;
        resolve(pinnedRequest(next.toString(), nextHeaders, redirects + 1));
        return;
      }
      const chunks = [];
      response.on("data", (chunk) => chunks.push(chunk));
      response.on("end", () =>
        resolve({
          status,
          headers: response.headers,
          body: Buffer.concat(chunks).toString("utf8"),
        }),
      );
      response.on("error", reject);
    });
    request.setTimeout(10_000, () => request.destroy(new Error("request timeout")));
    request.on("error", reject);
    request.end();
  });
}

async function collectCookies() {
  const jar = [];
  try {
    const response = await pinnedRequest(HOME, { "user-agent": UA });
    const raw = Array.isArray(response.headers["set-cookie"])
      ? response.headers["set-cookie"]
      : [];
    for (const entry of raw) {
      const pair = String(entry).split(";")[0];
      if (pair.includes("=")) jar.push(pair.trim());
    }
  } catch (error) {
    // The search call still works without a cookie on some networks; if it does
    // not, the caller falls back to the page.
  }
  return jar.join("; ");
}

async function searchVideos(query, limit = 20, options = {}) {
  if (disabled()) throw new Error("disabled");
  if (options.strictRobots) {
    const { checkRobots } = require("./robots");
    for (const target of [HOME, SEARCH]) {
      const decision = await checkRobots(target);
      if (!decision.allowed) {
        throw new Error(
          `robots_denied: ${target} (${decision.note || "matched a Disallow rule"})`,
        );
      }
    }
  }
  const cookie = await collectCookies();
  const url = `${SEARCH}?search_type=video&keyword=${encodeURIComponent(query)}&page=1`;
  const response = await pinnedRequest(url, {
    "user-agent": UA,
    referer: HOME,
    accept: "application/json",
    ...(cookie ? { cookie } : {}),
  });
  if (response.status < 200 || response.status >= 300) {
    throw new Error(`search API returned HTTP ${response.status}`);
  }
  const payload = JSON.parse(response.body);
  if (payload.code !== 0) {
    throw new Error(`search API code ${payload.code}: ${payload.message || "no message"}`);
  }
  const items = (payload.data && payload.data.result) || [];
  return items.slice(0, limit).map((item) => ({
    title: stripTags(item.title),
    url: item.arcurl || `https://www.bilibili.com/video/${item.bvid}/`,
    bvid: item.bvid || "",
    author: item.author || "",
    play: item.play,
    duration: item.duration || "",
    description: stripTags(item.description),
    source: "bilibili-api",
  }));
}

module.exports = { searchVideos, stripTags, disabled, pinnedRequest };
