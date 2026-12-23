"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const http = require("node:http");
const net = require("node:net");
const path = require("node:path");
const { spawnSync } = require("node:child_process");

const { startPinningProxy, connectTarget } = require("../lib/pinning-proxy");
const { resolvePublicAddress } = require("../lib/netguard");

function listen(server) {
  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => resolve(server.address().port));
  });
}

function startTarget(handler) {
  const server = http.createServer(handler);
  return listen(server).then((port) => ({ server, port }));
}

function proxyRequest(proxyPort, targetPort) {
  return new Promise((resolve, reject) => {
    const request = http.request(
      {
        host: "127.0.0.1",
        port: proxyPort,
        path: `http://127.0.0.1:${targetPort}/`,
        headers: { host: `127.0.0.1:${targetPort}` },
      },
      (response) => {
        let body = "";
        response.setEncoding("utf8");
        response.on("data", (chunk) => {
          body += chunk;
        });
        response.on("end", () => resolve({ status: response.statusCode, body }));
      },
    );
    request.on("error", reject);
    request.end();
  });
}

test("an allowed private target is proxied and pinned", async () => {
  let hits = 0;
  const target = await startTarget((req, res) => {
    hits += 1;
    res.end("hello from target");
  });
  const proxy = await startPinningProxy({ allowPrivate: true, allowedPorts: null });
  try {
    const response = await proxyRequest(proxy.port, target.port);
    assert.equal(response.status, 200);
    assert.equal(response.body, "hello from target");
    assert.equal(hits, 1);
  } finally {
    await proxy.close();
    target.server.close();
  }
});

test("a private target is refused before it is contacted", async () => {
  let hits = 0;
  const target = await startTarget((req, res) => {
    hits += 1;
    res.end("should not happen");
  });
  const proxy = await startPinningProxy({ allowPrivate: false, allowedPorts: null });
  try {
    const response = await proxyRequest(proxy.port, target.port);
    assert.equal(response.status, 403);
    assert.equal(hits, 0);
  } finally {
    await proxy.close();
    target.server.close();
  }
});

test("CONNECT is tunneled when allowed and refused when private", async () => {
  const echo = net.createServer((socket) => {
    socket.on("data", (chunk) => socket.write(chunk));
  });
  const echoPort = await listen(echo);

  const allowed = await startPinningProxy({ allowPrivate: true, allowedPorts: null });
  try {
    const response = await new Promise((resolve, reject) => {
      const socket = net.connect(allowed.port, "127.0.0.1", () => {
        socket.write(`CONNECT 127.0.0.1:${echoPort} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n`);
      });
      let buffer = "";
      socket.setEncoding("utf8");
      socket.on("data", (chunk) => {
        buffer += chunk;
        if (buffer.includes("\r\n\r\n")) {
          socket.write("ping");
        }
        if (buffer.includes("ping")) {
          socket.destroy();
          resolve(buffer);
        }
      });
      socket.on("error", reject);
    });
    assert.match(response, /200 Connection Established/);
    assert.match(response, /ping/);
  } finally {
    await allowed.close();
  }

  const denied = await startPinningProxy({ allowPrivate: false, allowedPorts: null });
  try {
    const response = await new Promise((resolve, reject) => {
      const socket = net.connect(denied.port, "127.0.0.1", () => {
        socket.write(`CONNECT 127.0.0.1:${echoPort} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n`);
      });
      let buffer = "";
      socket.setEncoding("utf8");
      socket.on("data", (chunk) => {
        buffer += chunk;
      });
      socket.on("close", () => resolve(buffer));
      socket.on("error", reject);
    });
    assert.match(response, /403 Forbidden/);
  } finally {
    await denied.close();
    echo.close();
  }
});

test("connect targets parse IPv4, IPv6 and a bare host", () => {
  assert.deepEqual(connectTarget("127.0.0.1:8080"), { host: "127.0.0.1", port: 8080 });
  assert.deepEqual(connectTarget("[::1]:443"), { host: "::1", port: 443 });
  assert.deepEqual(connectTarget("example.org"), { host: "example.org", port: 443 });
});

test("the address resolver refuses a private literal and honours allowPrivate", async () => {
  assert.equal(await resolvePublicAddress("127.0.0.1", 80), null);
  assert.equal(await resolvePublicAddress("127.0.0.1", 80, { allowPrivate: true }), "127.0.0.1");
});

test("a proxy token is required when configured", async () => {
  const target = await startTarget((req, res) => res.end("ok"));
  const token = "secret-token";
  const proxy = await startPinningProxy({
    allowPrivate: true,
    allowedPorts: null,
    token,
  });
  try {
    const denied = await proxyRequest(proxy.port, target.port);
    assert.equal(denied.status, 407);
    const auth = Buffer.from(`wf:${token}`).toString("base64");
    const allowed = await new Promise((resolve, reject) => {
      const request = http.request(
        {
          host: "127.0.0.1",
          port: proxy.port,
          path: `http://127.0.0.1:${target.port}/`,
          headers: {
            host: `127.0.0.1:${target.port}`,
            "proxy-authorization": `Basic ${auth}`,
          },
        },
        (response) => {
          let body = "";
          response.setEncoding("utf8");
          response.on("data", (chunk) => {
            body += chunk;
          });
          response.on("end", () => resolve({ status: response.statusCode, body }));
        },
      );
      request.on("error", reject);
      request.end();
    });
    assert.equal(allowed.status, 200);
    assert.equal(allowed.body, "ok");
  } finally {
    await proxy.close();
    target.server.close();
  }
});

test("a target port outside the allowlist is refused", async () => {
  const target = await startTarget((req, res) => res.end("nope"));
  const proxy = await startPinningProxy({
    allowPrivate: true,
    allowedPorts: [80],
  });
  try {
    const response = await proxyRequest(proxy.port, target.port);
    assert.equal(response.status, 403);
  } finally {
    await proxy.close();
    target.server.close();
  }
});

test("every request is resolved and checked again", async () => {
  let hits = 0;
  const target = await startTarget((req, res) => {
    hits += 1;
    res.end("ok");
  });
  const seen = [];
  const proxy = await startPinningProxy({
    allowPrivate: true,
    allowedPorts: null,
    resolve: async (host) => {
      seen.push(host);
      return host === "public.test" ? "127.0.0.1" : null;
    },
  });
  try {
    const allowed = await new Promise((resolve, reject) => {
      const request = http.request(
        {
          host: "127.0.0.1",
          port: proxy.port,
          path: `http://public.test:${target.port}/`,
          headers: { host: `public.test:${target.port}` },
        },
        (response) => {
          let body = "";
          response.setEncoding("utf8");
          response.on("data", (chunk) => {
            body += chunk;
          });
          response.on("end", () => resolve({ status: response.statusCode, body }));
        },
      );
      request.on("error", reject);
      request.end();
    });
    assert.equal(allowed.status, 200);
    assert.equal(allowed.body, "ok");
    assert.equal(hits, 1);

    const blocked = await new Promise((resolve, reject) => {
      const request = http.request(
        {
          host: "127.0.0.1",
          port: proxy.port,
          path: `http://blocked.test:${target.port}/`,
          headers: { host: `blocked.test:${target.port}` },
        },
        (response) => resolve(response.statusCode),
      );
      request.on("error", reject);
      request.end();
    });
    assert.equal(blocked, 403);
    assert.equal(hits, 1);
    assert.deepEqual(seen, ["public.test", "blocked.test"]);
  } finally {
    await proxy.close();
    target.server.close();
  }
});

test("an HTTP WebSocket upgrade is refused by the proxy", async () => {
  let upgrades = 0;
  const target = http.createServer((req, res) => res.end("no"));
  target.on("upgrade", (req, socket) => {
    upgrades += 1;
    socket.destroy();
  });
  const targetPort = await listen(target);
  const proxy = await startPinningProxy({ allowPrivate: true, allowedPorts: null });
  try {
    const response = await new Promise((resolve, reject) => {
      const request = http.request(
        {
          host: "127.0.0.1",
          port: proxy.port,
          path: `http://127.0.0.1:${targetPort}/`,
          headers: {
            host: `127.0.0.1:${targetPort}`,
            upgrade: "websocket",
            connection: "Upgrade",
          },
        },
        (res) => resolve(res.statusCode),
      );
      request.on("error", reject);
      request.end();
    });
    assert.equal(response, 403);
    assert.equal(upgrades, 0);
  } finally {
    await proxy.close();
    target.close();
  }
});

test("a resolver that never answers times out and releases the slot", async () => {
  const proxy = await startPinningProxy({
    allowPrivate: false,
    allowedPorts: null,
    upstreamTimeoutMs: 150,
    resolve: () => new Promise(() => {}),
  });
  const started = Date.now();
  try {
    const response = await proxyRequest(proxy.port, 80);
    assert.equal(response.status, 502);
    assert.ok(Date.now() - started < 4000, "the request was bounded");
  } finally {
    await proxy.close();
  }
});

test("a CONNECT handshake gets its own deadline", async () => {
  const { EventEmitter } = require("node:events");
  let destroyed = false;
  const hanging = () => {
    const socket = new EventEmitter();
    socket.destroy = () => {
      destroyed = true;
      socket.emit("close");
    };
    socket.setTimeout = () => socket;
    socket.write = () => true;
    socket.pipe = () => socket;
    return socket;
  };
  const proxy = await startPinningProxy({
    allowPrivate: false,
    allowedPorts: null,
    upstreamTimeoutMs: 150,
    resolve: async () => "93.184.216.34",
    connect: () => hanging(),
  });
  try {
    const result = await new Promise((resolve) => {
      const socket = net.connect(proxy.port, "127.0.0.1", () => {
        socket.write(
          "CONNECT public.test:443 HTTP/1.1\r\nHost: public.test:443\r\n\r\n",
        );
      });
      let data = "";
      socket.setEncoding("utf8");
      socket.on("data", (chunk) => {
        data += chunk;
      });
      socket.on("close", () => resolve(data));
      socket.on("error", () => resolve(data));
      setTimeout(() => {
        socket.destroy();
        resolve(data);
      }, 2000).unref();
    });
    assert.doesNotMatch(result, /200 Connection Established/);
    assert.equal(destroyed, true, "the upstream was torn down by the deadline");
  } finally {
    await proxy.close();
  }
});

test("a trickling HTTP response is bounded by an absolute deadline", async () => {
  const target = http.createServer((req, res) => {
    res.writeHead(200, { "Content-Type": "text/plain" });
    const ticker = setInterval(() => res.write("x"), 30);
    res.on("close", () => clearInterval(ticker));
  });
  const targetPort = await listen(target);
  const proxy = await startPinningProxy({
    allowPrivate: true,
    allowedPorts: null,
    upstreamTimeoutMs: 5000,
    requestMaxMs: 200,
  });
  const started = Date.now();
  try {
    await new Promise((resolve) => {
      const socket = net.connect(proxy.port, "127.0.0.1", () => {
        socket.write(
          `GET http://127.0.0.1:${targetPort}/ HTTP/1.1\r\n` +
            `Host: 127.0.0.1:${targetPort}\r\nConnection: close\r\n\r\n`,
        );
      });
      socket.resume();
      socket.on("close", resolve);
      socket.on("error", resolve);
      setTimeout(() => {
        socket.destroy();
        resolve();
      }, 3000).unref();
    });
    assert.ok(Date.now() - started < 2500, "the response was cut off");
  } finally {
    await proxy.close();
    target.close();
  }
});

test("DNS in-flight lookups are bounded and deduplicated", async () => {
  let calls = 0;
  const pending = [];
  const target = await startTarget((req, res) => res.end("ok"));
  const proxy = await startPinningProxy({
    allowPrivate: true,
    allowedPorts: null,
    upstreamTimeoutMs: 50,
    dnsInflightMax: 2,
    resolve: () => {
      calls += 1;
      return new Promise((resolve) => pending.push(() => resolve("127.0.0.1")));
    },
  });
  const via = (host) =>
    new Promise((resolve, reject) => {
      const request = http.request(
        {
          host: "127.0.0.1",
          port: proxy.port,
          path: `http://${host}:${target.port}/`,
          headers: { host: `${host}:${target.port}` },
        },
        (response) => {
          response.resume();
          response.on("end", () => resolve(response.statusCode));
        },
      );
      request.on("error", reject);
      request.end();
    });
  try {
    assert.equal(await via("h1.test"), 502);
    assert.equal(await via("h1.test"), 502, "the in-flight lookup is shared");
    assert.equal(calls, 1);
    assert.equal(await via("h2.test"), 502);
    assert.equal(calls, 2);
    assert.equal(await via("h3.test"), 502, "the limit is enforced");
    assert.equal(calls, 2, "no resolver call past the limit");
    pending.forEach((resolve) => resolve());
    await new Promise((resolve) => setTimeout(resolve, 100));
    assert.equal(await via("h4.test"), 502);
    assert.equal(calls, 3, "a slot was released when the lookup settled");
  } finally {
    await proxy.close();
    target.server.close();
  }
});

test("read-only proxy refuses disallowed methods and oversized uploads", async () => {
  let completedHits = 0;
  const target = await startTarget((req, res) => {
    req.resume();
    req.on("end", () => {
      completedHits += 1;
      res.end("ok");
    });
  });
  const proxy = await startPinningProxy({
    allowPrivate: true,
    allowedPorts: null,
    maxRequestBytes: 8,
  });
  const send = (options) =>
    new Promise((resolve, reject) => {
      const request = http.request(
        {
          host: "127.0.0.1",
          port: proxy.port,
          path: `http://127.0.0.1:${target.port}/`,
          headers: { host: `127.0.0.1:${target.port}` },
          ...options,
        },
        (response) => {
          response.resume();
          response.on("end", () => resolve(response.statusCode));
        },
      );
      request.on("error", reject);
      if (options.body) request.write(options.body);
      request.end();
    });
  try {
    assert.equal(
      await send({ method: "POST", headers: { host: `127.0.0.1:${target.port}` }, body: "x" }),
      405,
    );
    assert.equal(
      await send({
        method: "GET",
        headers: { host: `127.0.0.1:${target.port}`, "content-length": "99" },
      }),
      413,
    );
    const streamingProxy = await startPinningProxy({
      allowPrivate: true,
      allowedPorts: null,
      allowedMethods: new Set(["GET", "POST"]),
      maxRequestBytes: 8,
    });
    try {
      const status = await new Promise((resolve, reject) => {
        const request = http.request(
          {
            host: "127.0.0.1",
            port: streamingProxy.port,
            path: `http://127.0.0.1:${target.port}/`,
            method: "POST",
            headers: { host: `127.0.0.1:${target.port}` },
          },
          (response) => {
            response.resume();
            response.on("end", () => resolve(response.statusCode));
          },
        );
        request.on("error", () => resolve("error"));
        request.write("12345");
        request.write("67890");
        request.end();
      });
      assert.equal(status, 413);
    } finally {
      await streamingProxy.close();
    }
    assert.equal(completedHits, 0, "no disallowed or oversized request reached target end");
  } finally {
    await proxy.close();
    target.server.close();
  }
});

test("strict isolation refuses allow-private in the proxy and its CLI", () => {
  const savedStrict = process.env.WEB_FORAGER_STRICT_ISOLATION;
  const savedPrivate = process.env.WEB_FORAGER_ALLOW_PRIVATE;
  try {
    process.env.WEB_FORAGER_STRICT_ISOLATION = "1";
    delete process.env.WEB_FORAGER_ALLOW_PRIVATE;
    assert.throws(
      () =>
        startPinningProxy({
          allowPrivate: true,
          allowedPorts: null,
          resolve: async () => "127.0.0.1",
        }),
      /conflicts/,
    );
    process.env.WEB_FORAGER_ALLOW_PRIVATE = "yes";
    assert.throws(
      () =>
        startPinningProxy({
          allowedPorts: null,
          resolve: async () => "127.0.0.1",
        }),
      /conflicts/,
    );
  } finally {
    if (savedStrict === undefined) delete process.env.WEB_FORAGER_STRICT_ISOLATION;
    else process.env.WEB_FORAGER_STRICT_ISOLATION = savedStrict;
    if (savedPrivate === undefined) delete process.env.WEB_FORAGER_ALLOW_PRIVATE;
    else process.env.WEB_FORAGER_ALLOW_PRIVATE = savedPrivate;
  }

  const cli = path.resolve(__dirname, "..", "lib", "pinning-proxy-cli.js");
  const baseEnv = {
    ...process.env,
    WEB_FORAGER_PROXY_TOKEN: "cli-test",
    WEB_FORAGER_STRICT_ISOLATION: "",
    WEB_FORAGER_ALLOW_PRIVATE: "",
    WEB_FORAGER_RENDER_ALLOWED_PORTS: "",
  };
  const badPorts = spawnSync(process.execPath, [cli], {
    env: { ...baseEnv, WEB_FORAGER_RENDER_ALLOWED_PORTS: "8443,invalid" },
    input: "",
    encoding: "utf8",
    timeout: 5000,
  });
  assert.notEqual(badPorts.status, 0);
  assert.match(badPorts.stderr, /RENDER_ALLOWED_PORTS|valid ports/);
  const conflict = spawnSync(process.execPath, [cli], {
    env: {
      ...baseEnv,
      WEB_FORAGER_STRICT_ISOLATION: "1",
      WEB_FORAGER_ALLOW_PRIVATE: "1",
    },
    input: "",
    encoding: "utf8",
    timeout: 5000,
  });
  assert.notEqual(conflict.status, 0);
  assert.match(conflict.stderr, /conflicts/);
});
