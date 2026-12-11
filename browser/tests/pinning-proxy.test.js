"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const http = require("node:http");
const net = require("node:net");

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
  const proxy = await startPinningProxy({ allowPrivate: true });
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
  const proxy = await startPinningProxy({ allowPrivate: false });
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

  const allowed = await startPinningProxy({ allowPrivate: true });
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

  const denied = await startPinningProxy({ allowPrivate: false });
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
