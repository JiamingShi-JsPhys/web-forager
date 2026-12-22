"use strict";

// A bounded, DNS-pinned HTTP(S) fetch for the Playwright route guard.
//
// Playwright's `route.fetch()` buffers the whole response before returning, so
// a byte limit applied afterwards does not stop the initial allocation.  This
// helper connects to the address the guard checked and enforces the limit
// while the body (and its gzip/deflate/br decompression) is streaming.  A
// response is returned only when its decoded body fits both the per-request
// limit and the shared in-flight budget.

const http = require("node:http");
const https = require("node:https");
const net = require("node:net");
const zlib = require("node:zlib");
const { URL } = require("node:url");

const netguard = require("./netguard");

const DEFAULT_HEADER_TIMEOUT_MS = 30_000;
const DEFAULT_BODY_TIMEOUT_MS = 30_000;
const DEFAULT_TOTAL_TIMEOUT_MS = 120_000;

class RouteFetchError extends Error {
  constructor(code, message) {
    super(message);
    this.name = "RouteFetchError";
    this.code = code;
  }
}

function createByteBudget(limit) {
  if (!Number.isFinite(limit) || limit <= 0) {
    throw new RouteFetchError("invalid_budget", "byte budget must be positive");
  }
  let used = 0;
  return {
    get used() {
      return used;
    },
    get limit() {
      return limit;
    },
    reserve(bytes) {
      if (!Number.isFinite(bytes) || bytes < 0 || used + bytes > limit) {
        return false;
      }
      used += bytes;
      return true;
    },
    release(bytes) {
      used = Math.max(0, used - Math.max(0, Number(bytes) || 0));
    },
  };
}

const HOP_BY_HOP = new Set([
  "connection",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "te",
  "trailer",
  "transfer-encoding",
  "upgrade",
]);

function requestHeaders(input) {
  const out = {};
  for (const [rawKey, rawValue] of Object.entries(input || {})) {
    if (rawValue === undefined || rawValue === null) continue;
    const key = String(rawKey).toLowerCase();
    if (key.startsWith(":") || HOP_BY_HOP.has(key) || key === "host") continue;
    if (key === "content-length") continue;
    out[key] = Array.isArray(rawValue) ? rawValue.join(", ") : String(rawValue);
  }
  return out;
}

function responseHeaders(raw, bodyLength, status, method) {
  const out = {};
  for (const [rawKey, rawValue] of Object.entries(raw || {})) {
    const key = String(rawKey).toLowerCase();
    if (
      HOP_BY_HOP.has(key) ||
      key === "content-encoding" ||
      key === "content-length"
    ) {
      continue;
    }
    if (rawValue === undefined || rawValue === null) continue;
    if (Array.isArray(rawValue)) {
      out[key] = rawValue.join(key === "set-cookie" ? "\n" : ", ");
    } else {
      out[key] = String(rawValue);
    }
  }
  if (method !== "HEAD" && status !== 204 && status !== 304) {
    out["content-length"] = String(bodyLength);
  }
  return out;
}

function decodersFor(rawHeader) {
  const encodings = String(rawHeader || "")
    .split(",")
    .map((item) => item.trim().toLowerCase())
    .filter((item) => item && item !== "identity");
  const decoders = [];
  for (const encoding of encodings.reverse()) {
    if (encoding === "gzip" || encoding === "x-gzip") {
      decoders.push(zlib.createGunzip());
    } else if (encoding === "deflate") {
      decoders.push(zlib.createInflate());
    } else if (encoding === "br") {
      if (typeof zlib.createBrotliDecompress !== "function") {
        throw new RouteFetchError("unsupported_encoding", "brotli is unavailable");
      }
      decoders.push(zlib.createBrotliDecompress());
    } else {
      throw new RouteFetchError(
        "unsupported_encoding",
        `unsupported content-encoding: ${encoding}`,
      );
    }
  }
  return decoders;
}

async function boundedRouteFetch(rawUrl, options = {}) {
  const limit = options.limit;
  if (!Number.isFinite(limit) || limit <= 0) {
    throw new RouteFetchError("invalid_limit", "response limit must be positive");
  }
  const budget = options.budget || null;
  if (budget && typeof budget.reserve !== "function") {
    throw new RouteFetchError("invalid_budget", "budget.reserve is required");
  }
  let parsed;
  try {
    parsed = new URL(String(rawUrl));
  } catch {
    throw new RouteFetchError("invalid_url", "invalid URL");
  }
  if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
    throw new RouteFetchError("unsupported_scheme", `unsupported scheme: ${parsed.protocol}`);
  }
  const method = String(options.method || "GET").toUpperCase();
  const port = Number(parsed.port || (parsed.protocol === "https:" ? 443 : 80));
  const hostname = parsed.hostname.replace(/^\[|\]$/g, "");
  const address = await netguard.resolvePublicAddress(hostname, port, {
    allowPrivate: options.allowPrivate,
  });
  if (!address) {
    throw new RouteFetchError("private_target", `refusing private host: ${hostname}`);
  }

  const headerTimeoutMs = Number.isFinite(options.headerTimeoutMs)
    ? options.headerTimeoutMs
    : DEFAULT_HEADER_TIMEOUT_MS;
  const bodyTimeoutMs = Number.isFinite(options.bodyTimeoutMs)
    ? options.bodyTimeoutMs
    : DEFAULT_BODY_TIMEOUT_MS;
  const totalTimeoutMs = Number.isFinite(options.totalTimeoutMs)
    ? options.totalTimeoutMs
    : DEFAULT_TOTAL_TIMEOUT_MS;

  const headers = requestHeaders(options.headers);
  headers.host = parsed.host;
  // Only advertise encodings the streaming decoder can budget.
  headers["accept-encoding"] = "gzip, deflate, br";
  let payload = null;
  if (options.body && method !== "GET" && method !== "HEAD") {
    payload = Buffer.isBuffer(options.body)
      ? options.body
      : Buffer.from(String(options.body));
    headers["content-length"] = String(payload.length);
  }

  return await new Promise((resolve, reject) => {
    let finished = false;
    let response = null;
    let responseTimer = null;
    let idleTimer = null;
    let totalTimer = null;
    const decoders = [];
    const chunks = [];
    let total = 0;
    let reserved = 0;
    let released = false;

    const requestOptions = {
      host: address,
      port,
      path: `${parsed.pathname || "/"}${parsed.search || ""}`,
      method,
      headers,
      agent: false,
    };
    if (parsed.protocol === "https:" && !net.isIP(hostname)) {
      requestOptions.servername = hostname;
    }
    const transport = parsed.protocol === "https:" ? https : http;
    const request = transport.request(requestOptions);

    const release = () => {
      if (released) return;
      released = true;
      if (budget && reserved) budget.release(reserved);
      reserved = 0;
    };

    const clearTimers = () => {
      if (responseTimer) clearTimeout(responseTimer);
      if (idleTimer) clearTimeout(idleTimer);
      if (totalTimer) clearTimeout(totalTimer);
    };

    const fail = (code, message) => {
      if (finished) return;
      finished = true;
      clearTimers();
      release();
      try {
        request.destroy();
      } catch {
        // already closed
      }
      if (response) {
        try {
          response.destroy();
        } catch {
          // already closed
        }
      }
      for (const decoder of decoders) {
        try {
          decoder.destroy();
        } catch {
          // already closed
        }
      }
      reject(new RouteFetchError(code, message));
    };

    totalTimer = setTimeout(
      () => fail("timeout", "response exceeded the total deadline"),
      totalTimeoutMs,
    );
    responseTimer = setTimeout(
      () => fail("timeout", "response headers timed out"),
      headerTimeoutMs,
    );

    const armIdle = () => {
      if (idleTimer) clearTimeout(idleTimer);
      idleTimer = setTimeout(
        () => fail("timeout", "response body stalled"),
        bodyTimeoutMs,
      );
    };

    request.on("error", (error) => {
      fail("network_error", error && error.message ? error.message : "request failed");
    });

    request.on("response", (incoming) => {
      if (finished) {
        incoming.destroy();
        return;
      }
      response = incoming;
      if (responseTimer) {
        clearTimeout(responseTimer);
        responseTimer = null;
      }
      const status = response.statusCode || 0;
      const rawHeaders = response.headers || {};
      const declared = Number(rawHeaders["content-length"] || 0);
      if (Number.isFinite(declared) && declared > limit) {
        fail("body_limit", `declared body exceeds ${limit} bytes`);
        return;
      }
      if (method === "HEAD" || status === 204 || status === 304) {
        response.resume();
        response.on("end", () => {
          if (finished) return;
          finished = true;
          clearTimers();
          resolve({
            status,
            headers: responseHeaders(rawHeaders, 0, status, method),
            body: Buffer.alloc(0),
            release,
          });
        });
        response.on("error", (error) =>
          fail("network_error", error && error.message ? error.message : "response failed"),
        );
        return;
      }

      let decodersList;
      try {
        decodersList = decodersFor(rawHeaders["content-encoding"]);
      } catch (error) {
        fail(error.code || "decode_error", error.message || "invalid encoding");
        return;
      }
      decoders.push(...decodersList);

      let tail = response;
      if (decodersList.length) {
        for (const decoder of decodersList) {
          tail.pipe(decoder);
          tail = decoder;
        }
        tail.on("error", (error) =>
          fail("decode_error", error && error.message ? error.message : "decoder failed"),
        );
        for (const decoder of decodersList.slice(0, -1)) {
          decoder.on("error", (error) =>
            fail("decode_error", error && error.message ? error.message : "decoder failed"),
          );
        }
      }

      armIdle();
      response.on("data", () => armIdle());
      response.on("aborted", () => fail("network_error", "response aborted"));
      response.on("error", (error) =>
        fail("network_error", error && error.message ? error.message : "response failed"),
      );
      tail.on("data", (chunk) => {
        if (finished) return;
        const size = chunk.length;
        if (total + size > limit) {
          fail("body_limit", `response body exceeds ${limit} bytes`);
          return;
        }
        if (budget && !budget.reserve(size)) {
          fail("budget_exhausted", "shared response byte budget is exhausted");
          return;
        }
        reserved += size;
        total += size;
        chunks.push(chunk);
      });
      tail.on("end", () => {
        if (finished) return;
        finished = true;
        clearTimers();
        resolve({
          status,
          headers: responseHeaders(rawHeaders, total, status, method),
          body: Buffer.concat(chunks, total),
          release,
        });
      });
    });

    if (payload) request.write(payload);
    request.end();
  });
}

module.exports = {
  RouteFetchError,
  boundedRouteFetch,
  createByteBudget,
};
