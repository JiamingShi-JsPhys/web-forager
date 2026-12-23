"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const http = require("node:http");
const zlib = require("node:zlib");

const {
  boundedRouteFetch,
  createByteBudget,
} = require("../lib/route-fetch");
const { createNetworkLimiter } = require("../lib/network-policy");

function listen(handler) {
  return new Promise((resolve) => {
    const server = http.createServer(handler);
    server.listen(0, "127.0.0.1", () => {
      const port = server.address().port;
      resolve({ server, port, url: `http://127.0.0.1:${port}` });
    });
  });
}

function close(server) {
  return new Promise((resolve) => {
    if (typeof server.closeAllConnections === "function") server.closeAllConnections();
    server.close(() => resolve());
  });
}

const LOCAL = { allowPrivate: true, allowedPorts: null };

test("a small pinned response is returned with decoded bytes and headers", async () => {
  let seenHost = "";
  let seenCookie = "";
  const { server, port, url } = await listen((req, res) => {
    seenHost = req.headers.host;
    seenCookie = req.headers.cookie || "";
    res.writeHead(200, { "content-type": "text/plain", "x-test": "ok" });
    res.end("hello world");
  });
  try {
    const result = await boundedRouteFetch(`${url}/page?q=1`, {
      limit: 1024,
      ...LOCAL,
      headers: {
        accept: "*/*",
        host: "spoofed.test",
        cookie: "session=abc; theme=dark",
      },
    });
    try {
      assert.equal(seenHost, `127.0.0.1:${port}`);
      assert.equal(seenCookie, "session=abc; theme=dark");
      assert.equal(result.status, 200);
      assert.equal(result.headers["content-type"], "text/plain");
      assert.equal(result.headers["x-test"], "ok");
      assert.equal(result.headers["content-length"], "11");
      assert.equal(result.body.toString(), "hello world");
    } finally {
      result.release();
    }
  } finally {
    await close(server);
  }
});

test("a chunked response over the limit is refused while streaming", async () => {
  let chunksSent = 0;
  const { server, url } = await listen((req, res) => {
    res.writeHead(200, { "content-type": "application/octet-stream" });
    const timer = setInterval(() => {
      if (res.destroyed || res.writableEnded) return;
      chunksSent += 1;
      res.write(Buffer.alloc(64 * 1024, 0x61));
    }, 5);
    res.on("close", () => clearInterval(timer));
  });
  try {
    await assert.rejects(
      boundedRouteFetch(`${url}/big`, { limit: 256 * 1024, ...LOCAL }),
      (error) => error.code === "body_limit",
    );
    assert.ok(chunksSent < 100, `server was cut off early (sent ${chunksSent} chunks)`);
  } finally {
    await close(server);
  }
});

test("a declared content-length over the limit is refused before the body", async () => {
  const { server, url } = await listen((req, res) => {
    res.writeHead(200, { "content-length": "999999999" });
    res.flushHeaders();
    // Deliberately no body: the client must refuse from the headers alone.
  });
  try {
    const started = Date.now();
    await assert.rejects(
      boundedRouteFetch(`${url}/declared`, {
        limit: 1024,
        ...LOCAL,
        bodyTimeoutMs: 5000,
      }),
      (error) => error.code === "body_limit",
    );
    assert.ok(Date.now() - started < 1000, "refused without waiting for a body");
  } finally {
    await close(server);
  }
});

test("compressed bodies are capped after decompression", async () => {
  const big = Buffer.alloc(2 * 1024 * 1024, 0x41);
  const encoders = [
    ["gzip", (value) => zlib.gzipSync(value)],
    ["deflate", (value) => zlib.deflateSync(value)],
  ];
  if (typeof zlib.brotliCompressSync === "function") {
    encoders.push(["br", (value) => zlib.brotliCompressSync(value)]);
  }
  for (const [encoding, encode] of encoders) {
    const compressed = encode(big);
    assert.ok(compressed.length < 64 * 1024, `${encoding} compresses the bomb`);
    const { server, url } = await listen((req, res) => {
      res.writeHead(200, {
        "content-encoding": encoding,
        "content-type": "text/plain",
      });
      res.end(req.url === "/small" ? encode(Buffer.from("hello")) : compressed);
    });
    try {
      await assert.rejects(
        boundedRouteFetch(`${url}/bomb`, {
          limit: 1024 * 1024,
          ...LOCAL,
        }),
        (error) => error.code === "body_limit",
        encoding,
      );
      const small = await boundedRouteFetch(`${url}/small`, {
        limit: 1024,
        ...LOCAL,
      });
      try {
        assert.equal(small.headers["content-encoding"], undefined, encoding);
        assert.equal(small.headers["content-length"], "5", encoding);
        assert.equal(small.body.toString(), "hello", encoding);
      } finally {
        small.release();
      }
    } finally {
      await close(server);
    }
  }
});

test("concurrent responses share an in-flight byte budget including the concat copy", async () => {
  const { server, url } = await listen((req, res) => {
    res.writeHead(200, { "content-type": "application/octet-stream" });
    res.end(Buffer.alloc(400, 0x62));
  });
  const budget = createByteBudget(1000);
  try {
    const first = await boundedRouteFetch(`${url}/one`, {
      limit: 1000,
      budget,
      ...LOCAL,
    });
    // 400 bytes of chunks + 400 bytes of Buffer.concat.
    assert.equal(budget.used, 800);
    await assert.rejects(
      boundedRouteFetch(`${url}/two`, { limit: 1000, budget, ...LOCAL }),
      (error) => error.code === "budget_exhausted",
    );
    first.release();
    assert.equal(budget.used, 0);
    const second = await boundedRouteFetch(`${url}/three`, {
      limit: 1000,
      budget,
      ...LOCAL,
    });
    second.release();
  } finally {
    await close(server);
  }
});

test("the contiguous concat copy must fit in the budget before it is allocated", async () => {
  const { server, url } = await listen((req, res) => {
    res.writeHead(200, { "content-type": "application/octet-stream" });
    res.end(Buffer.alloc(600, 0x63));
  });
  const budget = createByteBudget(1000);
  try {
    await assert.rejects(
      boundedRouteFetch(`${url}/too-big-to-copy`, {
        limit: 1000,
        budget,
        ...LOCAL,
      }),
      (error) => error.code === "budget_exhausted",
    );
    assert.equal(budget.used, 0, "failed fetch releases all reservations");
  } finally {
    await close(server);
  }
});

test("redirects are returned to the caller, not followed", async () => {
  let targetHits = 0;
  const { server, url } = await listen((req, res) => {
    if (req.url === "/target") {
      targetHits += 1;
      res.writeHead(200);
      res.end("target");
      return;
    }
    res.writeHead(302, { location: "/target" });
    res.end();
  });
  try {
    const result = await boundedRouteFetch(`${url}/redirect`, {
      limit: 1024,
      ...LOCAL,
    });
    result.release();
    assert.equal(result.status, 302);
    assert.equal(result.headers.location, "/target");
    assert.equal(targetHits, 0);
  } finally {
    await close(server);
  }
});

test("a private target is refused unless explicitly allowed", async () => {
  const { server, url } = await listen((req, res) => {
    res.writeHead(200);
    res.end("local");
  });
  try {
    await assert.rejects(
      boundedRouteFetch(`${url}/`, { limit: 1024, allowedPorts: null }),
      (error) => error.code === "private_target",
    );
  } finally {
    await close(server);
  }
});

test("header and body stalls are bounded by timeouts", async () => {
  const hanging = await listen(() => {
    // Never sends headers.
  });
  try {
    await assert.rejects(
      boundedRouteFetch(`${hanging.url}/hang`, {
        limit: 1024,
        ...LOCAL,
        headerTimeoutMs: 100,
        totalTimeoutMs: 5000,
      }),
      (error) => error.code === "timeout",
    );
  } finally {
    await close(hanging.server);
  }

  const trickling = await listen((req, res) => {
    res.writeHead(200, { "content-type": "text/plain" });
    res.write("partial");
    // Never ends.
  });
  try {
    await assert.rejects(
      boundedRouteFetch(`${trickling.url}/stall`, {
        limit: 1024,
        ...LOCAL,
        bodyTimeoutMs: 100,
        totalTimeoutMs: 5000,
      }),
      (error) => error.code === "timeout",
    );
  } finally {
    await close(trickling.server);
  }
});

test("POST method and body are forwarded only when explicitly allowed", async () => {
  let seenMethod = "";
  let seenBody = "";
  let hits = 0;
  const { server, url } = await listen((req, res) => {
    hits += 1;
    seenMethod = req.method;
    const chunks = [];
    req.on("data", (chunk) => chunks.push(chunk));
    req.on("end", () => {
      seenBody = Buffer.concat(chunks).toString();
      res.writeHead(201, { "content-type": "text/plain" });
      res.end("created");
    });
  });
  try {
    await assert.rejects(
      boundedRouteFetch(`${url}/submit`, {
        method: "POST",
        headers: { "content-type": "text/plain" },
        body: Buffer.from("payload"),
        limit: 1024,
        ...LOCAL,
      }),
      (error) => error.code === "method_not_allowed",
    );
    assert.equal(hits, 0);

    const result = await boundedRouteFetch(`${url}/submit`, {
      method: "POST",
      allowedMethods: new Set(["GET", "HEAD", "POST"]),
      headers: { "content-type": "text/plain" },
      body: Buffer.from("payload"),
      limit: 1024,
      ...LOCAL,
    });
    result.release();
    assert.equal(result.status, 201);
    assert.equal(seenMethod, "POST");
    assert.equal(seenBody, "payload");
  } finally {
    await close(server);
  }
});

test("an upload above the request-body limit is refused before contact", async () => {
  let hits = 0;
  const { server, url } = await listen((req, res) => {
    hits += 1;
    res.end("ok");
  });
  try {
    await assert.rejects(
      boundedRouteFetch(`${url}/upload`, {
        method: "POST",
        allowedMethods: new Set(["GET", "HEAD", "POST"]),
        body: Buffer.from("too long"),
        maxRequestBytes: 5,
        limit: 1024,
        ...LOCAL,
      }),
      (error) => error.code === "request_body_limit",
    );
    assert.equal(hits, 0);
  } finally {
    await close(server);
  }
});

test("the target-port allowlist is enforced before any connection", async () => {
  let hits = 0;
  const { server, port, url } = await listen((req, res) => {
    hits += 1;
    res.end("ok");
  });
  try {
    await assert.rejects(
      boundedRouteFetch(`${url}/`, {
        limit: 1024,
        allowPrivate: true,
        allowedPorts: [80, 443],
      }),
      (error) => error.code === "port_not_allowed",
    );
    assert.equal(hits, 0, "the server was never contacted");
    const allowed = await boundedRouteFetch(`${url}/`, {
      limit: 1024,
      allowPrivate: true,
      allowedPorts: [port],
    });
    allowed.release();
    assert.equal(allowed.status, 200);
    assert.equal(hits, 1);
  } finally {
    await close(server);
  }
});

test("default policy refuses 8080 and 8443 before DNS or connect", async () => {
  for (const target of [
    "http://public.invalid:8080/",
    "https://public.invalid:8443/",
  ]) {
    await assert.rejects(
      boundedRouteFetch(target, { limit: 1024, allowPrivate: true }),
      (error) => error.code === "port_not_allowed",
      target,
    );
  }
});

test("an invalid port policy or strict/private conflict fails closed", async () => {
  const savedPorts = process.env.WEB_FORAGER_BROWSER_ALLOWED_PORTS;
  const savedStrict = process.env.WEB_FORAGER_STRICT_ISOLATION;
  const savedPrivate = process.env.WEB_FORAGER_ALLOW_PRIVATE;
  try {
    process.env.WEB_FORAGER_BROWSER_ALLOWED_PORTS = "8443,invalid";
    await assert.rejects(
      boundedRouteFetch("http://127.0.0.1:80/", {
        limit: 1024,
        allowPrivate: true,
      }),
      (error) => error.code === "invalid_port_policy",
    );
    delete process.env.WEB_FORAGER_BROWSER_ALLOWED_PORTS;
    process.env.WEB_FORAGER_STRICT_ISOLATION = "1";
    process.env.WEB_FORAGER_ALLOW_PRIVATE = "1";
    await assert.rejects(
      boundedRouteFetch("http://127.0.0.1:80/", {
        limit: 1024,
        allowedPorts: null,
      }),
      (error) => error.code === "strict_isolation_conflict",
    );
  } finally {
    if (savedPorts === undefined) delete process.env.WEB_FORAGER_BROWSER_ALLOWED_PORTS;
    else process.env.WEB_FORAGER_BROWSER_ALLOWED_PORTS = savedPorts;
    if (savedStrict === undefined) delete process.env.WEB_FORAGER_STRICT_ISOLATION;
    else process.env.WEB_FORAGER_STRICT_ISOLATION = savedStrict;
    if (savedPrivate === undefined) delete process.env.WEB_FORAGER_ALLOW_PRIVATE;
    else process.env.WEB_FORAGER_ALLOW_PRIVATE = savedPrivate;
  }
});

test("a shared limiter refuses an active request while a download is streaming", async () => {
  let releaseBody;
  let notifyStarted;
  const started = new Promise((resolve) => {
    notifyStarted = resolve;
  });
  const gate = new Promise((resolve) => {
    releaseBody = resolve;
  });
  const { server, url } = await listen(async (req, res) => {
    notifyStarted();
    res.writeHead(200);
    res.write("part");
    await gate;
    res.end("end");
  });
  const limiter = createNetworkLimiter({ maxActive: 1 });
  let first;
  try {
    first = boundedRouteFetch(`${url}/stream`, {
      limit: 1024,
      ...LOCAL,
      limiter,
    });
    await started;
    await assert.rejects(
      boundedRouteFetch(`${url}/other`, {
        limit: 1024,
        ...LOCAL,
        limiter,
      }),
      (error) => error.code === "request_limit",
    );
    releaseBody();
    const result = await first;
    result.release();
    assert.equal(limiter.active, 0);
  } finally {
    releaseBody();
    if (first) {
      try {
        (await first).release();
      } catch {
        // already rejected
      }
    }
    await close(server);
  }
});
