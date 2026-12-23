"use strict";

// A local egress proxy that pins every connection to the IP the guard checked.
// Chromium is launched with a proxy config pointing here, so HTTP, HTTPS
// CONNECT, redirects, subresources and WebSockets all pass through one place;
// the proxy resolves once, checks every answer and connects to that address.
// The Host header and TLS SNI stay in the client's bytes, so pinning does not
// break certificate verification.

const crypto = require("node:crypto");
const http = require("node:http");
const net = require("node:net");
const { URL } = require("node:url");

const { resolvePublicAddress } = require("./netguard");
const {
  DEFAULT_DNS_INFLIGHT,
  DEFAULT_MAX_ACTIVE,
  DEFAULT_PORTS,
  assertNoStrictIsolationConflict,
  browserAllowedMethods,
  createNetworkLimiter,
  methodAllowed,
  parseAllowPrivate,
  portAllowed: policyPortAllowed,
  strictIsolation,
} = require("./network-policy");

const DEFAULT_MAX_REQUEST_BYTES = 1024 * 1024;

function resolveMaxRequestBytes(raw) {
  if (raw === undefined || raw === null || String(raw).trim() === "") {
    return DEFAULT_MAX_REQUEST_BYTES;
  }
  const value = Number(raw);
  if (!Number.isFinite(value) || value <= 0) return null;
  return Math.floor(value);
}

const DEFAULT_UPSTREAM_TIMEOUT_MS = 30_000;
const DEFAULT_TUNNEL_IDLE_MS = 120_000;
const DEFAULT_TUNNEL_MAX_MS = 600_000;
const DEFAULT_REQUEST_MAX_MS = 120_000;

function connectTarget(raw) {
  const value = String(raw || "");
  const bracketed = value.match(/^\[([^\]]+)\]:(\d+)$/);
  if (bracketed) return { host: bracketed[1], port: Number(bracketed[2]) };
  const plain = value.match(/^([^:]+):(\d+)$/);
  if (plain) return { host: plain[1], port: Number(plain[2]) };
  return { host: value, port: 443 };
}

function startPinningProxy(options = {}) {
  const allowPrivate = parseAllowPrivate(options.allowPrivate);
  assertNoStrictIsolationConflict();
  if (allowPrivate && strictIsolation()) {
    throw new Error(
      "WEB_FORAGER_STRICT_ISOLATION=1 conflicts with allowPrivate: " +
        "strict isolation requires public-address checks and DNS pinning",
    );
  }
  const customResolver = options.resolve || null;
  const resolver = customResolver || resolvePublicAddress;
  const connect = options.connect || net.connect;
  const token = options.token ? String(options.token) : "";
  const expectedAuth = token
    ? `Basic ${Buffer.from(`wf:${token}`).toString("base64")}`
    : "";
  const allowedPorts =
    options.allowedPorts === null
      ? null
      : new Set((options.allowedPorts || DEFAULT_PORTS).map(Number));
  const allowedMethods =
    options.allowedMethods === undefined
      ? browserAllowedMethods()
      : options.allowedMethods;
  if (!allowedMethods) {
    throw new Error(
      "WEB_FORAGER_BROWSER_ALLOW_METHODS must be a comma-separated list of " +
        "known HTTP methods",
    );
  }
  const maxRequestBytes =
    options.maxRequestBytes === undefined
      ? resolveMaxRequestBytes(process.env.WEB_FORAGER_BROWSER_MAX_REQUEST_BYTES)
      : Number(options.maxRequestBytes);
  if (!Number.isFinite(maxRequestBytes) || maxRequestBytes <= 0) {
    throw new Error(
      "WEB_FORAGER_BROWSER_MAX_REQUEST_BYTES must be a positive number of bytes",
    );
  }
  const upstreamTimeoutMs = Number(
    options.upstreamTimeoutMs || DEFAULT_UPSTREAM_TIMEOUT_MS,
  );
  const tunnelIdleMs = Number(options.tunnelIdleMs || DEFAULT_TUNNEL_IDLE_MS);
  const tunnelMaxMs = Number(options.tunnelMaxMs || DEFAULT_TUNNEL_MAX_MS);
  const requestMaxMs = Number(options.requestMaxMs || DEFAULT_REQUEST_MAX_MS);
  const limiter =
    options.limiter ||
    createNetworkLimiter({
      maxActive: options.maxActive || DEFAULT_MAX_ACTIVE,
      dnsInflightMax: options.dnsInflightMax || DEFAULT_DNS_INFLIGHT,
      dnsTimeoutMs: upstreamTimeoutMs,
    });

  const sockets = new Set();
  const tunnels = new Set();
  let shuttingDown = false;
  const upstreams = new Set();

  function authorized(req) {
    if (!expectedAuth) return true;
    const value = String(req.headers["proxy-authorization"] || "");
    const left = Buffer.from(value);
    const right = Buffer.from(expectedAuth);
    return left.length === right.length && crypto.timingSafeEqual(left, right);
  }

  function portAllowed(port) {
    return policyPortAllowed(port, allowedPorts);
  }

  function challenge(res) {
    res.writeHead(407, {
      "Proxy-Authenticate": 'Basic realm="web-forager"',
      "Content-Length": "0",
    });
    res.end();
  }

  function limited(res) {
    res.writeHead(503, { "Content-Length": "0" });
    res.end();
  }

  function deadline(ms, onExpire) {
    const timer = setTimeout(onExpire, ms);
    if (typeof timer.unref === "function") timer.unref();
    return timer;
  }

  // DNS resolution and the TCP handshake both happen before any socket idle
  // timeout can apply, so each gets its own absolute deadline.  The shared
  // limiter fails closed when all DNS slots are in flight, shares one promise
  // per hostname, and holds a timed-out slot until the underlying lookup
  // settles.  The default resolver is netguard itself, which uses the same
  // limiter and DNS cache; a custom resolver is wrapped here.
  function resolveWithDeadline(host, port) {
    const lookup = customResolver
      ? limiter.resolve(
          host,
          port,
          () => customResolver(host, port, { allowPrivate }),
          {
            timeoutMs: upstreamTimeoutMs,
            isClosed: () => shuttingDown,
          },
        )
      : resolver(host, port, {
          allowPrivate,
          limiter,
          timeoutMs: upstreamTimeoutMs,
          isClosed: () => shuttingDown,
        });
    return Promise.resolve(lookup).then((address) => {
      if (shuttingDown) throw new Error("proxy closed");
      return address;
    });
  }

  const server = http.createServer((req, res) => {
    if (shuttingDown) {
      res.writeHead(503, { "Content-Length": "0" });
      res.end();
      return;
    }
    // A WebSocket starts as an HTTP Upgrade.  The bridge also routes and
    // closes ws/wss, but the proxy must not tunnel an upgrade either.
    if (String(req.headers.upgrade || "").toLowerCase() === "websocket") {
      res.writeHead(403, { "Content-Length": "0" });
      res.end();
      return;
    }
    let target;
    try {
      target = new URL(String(req.url || ""));
    } catch {
      res.writeHead(400);
      res.end("bad proxy request");
      return;
    }
    if (target.protocol !== "http:") {
      res.writeHead(400);
      res.end("only absolute http:// proxy requests are supported");
      return;
    }
    if (!authorized(req)) {
      challenge(res);
      return;
    }
    const host = target.hostname;
    const port = Number(target.port || 80);
    if (!portAllowed(port)) {
      res.writeHead(403);
      res.end("port not allowed");
      return;
    }
    const method = String(req.method || "GET").toUpperCase();
    if (!methodAllowed(method, allowedMethods)) {
      res.writeHead(405, { "Content-Length": "0", Connection: "close" });
      res.end();
      return;
    }
    const declared = Number(req.headers["content-length"] || 0);
    if (Number.isFinite(declared) && declared > maxRequestBytes) {
      res.writeHead(413, { "Content-Length": "0", Connection: "close" });
      res.end();
      return;
    }
    const releaseSlot = limiter.tryAcquireActive();
    if (!releaseSlot) {
      limited(res);
      return;
    }
    let upstream = null;
    let finished = false;
    let receivedBytes = 0;
    let bodyRejected = false;
    const finish = () => {
      if (finished) return;
      finished = true;
      releaseSlot();
      if (upstream) upstreams.delete(upstream);
    };
    req.on("data", (chunk) => {
      receivedBytes += chunk.length;
      if (bodyRejected) return;
      if (receivedBytes > maxRequestBytes) {
        bodyRejected = true;
        if (upstream) upstream.destroy(new Error("request body limit"));
        try {
          req.unpipe();
        } catch {
          // no pipe yet
        }
        if (!res.headersSent) {
          res.writeHead(413, { "Content-Length": "0", Connection: "close" });
        }
        res.end();
        finish();
        req.resume();
      }
    });
    req.pause();

    resolveWithDeadline(host, port)
      .then((address) => {
        if (bodyRejected || finished) return;
        if (!address) {
          res.writeHead(403);
          res.end("blocked by web-forager");
          finish();
          return;
        }
        const headers = { ...req.headers, host: target.host };
        delete headers["proxy-authorization"];
        delete headers["proxy-connection"];
        let setupTimer = null;
        let responseTimer = null;
        upstream = http.request(
          {
            host: address,
            port,
            method: req.method,
            path: `${target.pathname}${target.search}`,
            headers,
          },
          (upstreamResponse) => {
            if (setupTimer) clearTimeout(setupTimer);
            res.writeHead(upstreamResponse.statusCode || 502, upstreamResponse.headers);
            upstreamResponse.on("end", () => clearTimeout(responseTimer));
            upstreamResponse.on("close", () => clearTimeout(responseTimer));
            upstreamResponse.pipe(res);
          },
        );
        upstreams.add(upstream);
        // This timer covers DNS -> TCP connect -> response headers.  A
        // ClientRequest timeout starts only once a socket exists, so it
        // cannot bound the handshake by itself.
        setupTimer = deadline(upstreamTimeoutMs, () => {
          if (upstream) upstream.destroy(new Error("connect timeout"));
        });
        // An inactivity timeout is not a total budget: a server that sends a
        // byte just inside the interval keeps the socket alive forever. This
        // absolute deadline bounds headers plus the whole body.
        responseTimer = deadline(requestMaxMs, () => {
          if (upstream) upstream.destroy(new Error("response deadline"));
        });
        upstream.on("socket", (socket) => {
          if (!socket.connecting) clearTimeout(setupTimer);
          else socket.once("connect", () => clearTimeout(setupTimer));
        });
        upstream.setTimeout(upstreamTimeoutMs, () => upstream.destroy());
        upstream.on("error", () => {
          clearTimeout(setupTimer);
          clearTimeout(responseTimer);
          if (!res.writableEnded) {
            if (!res.headersSent) res.writeHead(502);
            res.end("upstream failed");
          }
        });
        upstream.on("close", () => {
          clearTimeout(setupTimer);
          clearTimeout(responseTimer);
          finish();
        });
        res.on("close", () => {
          clearTimeout(setupTimer);
          clearTimeout(responseTimer);
          if (upstream) upstream.destroy();
          finish();
        });
        req.on("aborted", () => {
          clearTimeout(setupTimer);
          clearTimeout(responseTimer);
          if (upstream) upstream.destroy();
          finish();
        });
        req.pipe(upstream);
      })
      .catch(() => {
        if (!res.writableEnded) {
          if (!res.headersSent) res.writeHead(502);
          res.end("resolution failed");
        }
        finish();
      });
  });

  server.on("connect", (req, clientSocket, head) => {
    if (shuttingDown) {
      clientSocket.end("HTTP/1.1 503 Service Unavailable\r\n\r\n");
      return;
    }
    sockets.add(clientSocket);
    clientSocket.on("close", () => sockets.delete(clientSocket));
    if (!authorized(req)) {
      clientSocket.end(
        'HTTP/1.1 407 Proxy Authentication Required\r\nProxy-Authenticate: Basic realm="web-forager"\r\nContent-Length: 0\r\n\r\n',
      );
      return;
    }
    const { host, port } = connectTarget(req.url);
    if (!portAllowed(port)) {
      clientSocket.end("HTTP/1.1 403 Forbidden\r\n\r\n");
      return;
    }
    const releaseSlot = limiter.tryAcquireActive();
    if (!releaseSlot) {
      clientSocket.end("HTTP/1.1 503 Service Unavailable\r\n\r\n");
      return;
    }
    let upstream = null;
    let closed = false;
    const finish = () => {
      if (closed) return;
      closed = true;
      releaseSlot();
      if (upstream) tunnels.delete(upstream);
    };

    resolveWithDeadline(host, port)
      .then((address) => {
        if (!address) {
          clientSocket.end("HTTP/1.1 403 Forbidden\r\n\r\n");
          finish();
          return;
        }
        const setupTimer = deadline(upstreamTimeoutMs, () => {
          if (upstream) upstream.destroy();
          clientSocket.destroy();
        });
        upstream = connect(port, address);
        upstream.once("connect", () => {
          clearTimeout(setupTimer);
          tunnels.add(upstream);
          upstream.setTimeout(tunnelIdleMs, () => {
            upstream.destroy();
            clientSocket.destroy();
          });
          const lifetime = setTimeout(() => {
            upstream.destroy();
            clientSocket.destroy();
          }, tunnelMaxMs);
          lifetime.unref();
          upstream.on("close", () => clearTimeout(lifetime));
          clientSocket.write("HTTP/1.1 200 Connection Established\r\n\r\n");
          if (head && head.length) upstream.write(head);
          clientSocket.pipe(upstream);
          upstream.pipe(clientSocket);
        });
        upstream.on("error", () => {
          clearTimeout(setupTimer);
          clientSocket.destroy();
        });
        upstream.on("close", () => {
          clearTimeout(setupTimer);
          finish();
        });
        clientSocket.on("error", () => upstream.destroy());
        clientSocket.on("close", () => {
          if (upstream) upstream.destroy();
          finish();
        });
      })
      .catch(() => {
        clientSocket.end("HTTP/1.1 502 Bad Gateway\r\n\r\n");
        finish();
      });
  });

  server.on("connection", (socket) => {
    sockets.add(socket);
    socket.on("close", () => sockets.delete(socket));
  });

  return new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      resolve({
        port: server.address().port,
        close: () =>
          new Promise((done) => {
            shuttingDown = true;
            for (const upstream of upstreams) upstream.destroy();
            for (const tunnel of tunnels) tunnel.destroy();
            for (const socket of sockets) socket.destroy();
            if (typeof server.closeAllConnections === "function") {
              server.closeAllConnections();
            }
            server.close(() => done());
          }),
      });
    });
  });
}

module.exports = {
  startPinningProxy,
  connectTarget,
  DEFAULT_PORTS,
};
