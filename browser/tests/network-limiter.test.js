"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const http = require("node:http");

const { createNetworkLimiter } = require("../lib/network-policy");
const { startPinningProxy } = require("../lib/pinning-proxy");
const { boundedRouteFetch } = require("../lib/route-fetch");

test("active slots are bounded and released idempotently", () => {
  const limiter = createNetworkLimiter({ maxActive: 2 });
  const first = limiter.tryAcquireActive();
  const second = limiter.tryAcquireActive();
  assert.ok(first);
  assert.ok(second);
  assert.equal(limiter.tryAcquireActive(), null);
  assert.equal(limiter.activeRejected, 1);
  first();
  first();
  assert.equal(limiter.active, 1);
  const third = limiter.tryAcquireActive();
  assert.ok(third);
  second();
  third();
  assert.equal(limiter.active, 0);
});

test("DNS lookups are deduplicated and capped; a timeout holds the slot until settle", async () => {
  let calls = 0;
  const pending = [];
  const limiter = createNetworkLimiter({
    dnsInflightMax: 2,
    dnsTimeoutMs: 30,
  });
  const lookup = () => {
    calls += 1;
    return new Promise((resolve) => pending.push(resolve));
  };
  const first = limiter.resolve("h1.test", 80, lookup);
  const duplicate = limiter.resolve("H1.TEST", 80, lookup);
  assert.equal(first, duplicate, "in-flight lookups share one promise");
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(calls, 1);

  const second = limiter.resolve("h2.test", 80, lookup);
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(calls, 2);
  await assert.rejects(
    limiter.resolve("h3.test", 80, lookup),
    (error) => error.code === "dns_inflight_limit",
  );
  assert.equal(calls, 2);

  await assert.rejects(first, (error) => error.code === "dns_timeout");
  // The underlying resolver is still pending, so the slot remains held.
  assert.equal(limiter.dnsActive, 2);
  await assert.rejects(
    limiter.resolve("h4.test", 80, lookup),
    (error) => error.code === "dns_inflight_limit",
  );
  for (const resolve of pending) resolve("93.184.216.34");
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.equal(limiter.dnsActive, 0);
  const after = await limiter.resolve("h5.test", 80, async () => "93.184.216.34");
  assert.equal(after, "93.184.216.34");
});

test("a resolver that rejects releases its DNS slot", async () => {
  const limiter = createNetworkLimiter({ dnsInflightMax: 1 });
  await assert.rejects(
    limiter.resolve("bad.test", 80, async () => {
      throw new Error("lookup failed");
    }),
    /lookup failed/,
  );
  assert.equal(limiter.dnsActive, 0);
  const address = await limiter.resolve(
    "good.test",
    80,
    async () => "93.184.216.34",
  );
  assert.equal(address, "93.184.216.34");
});

test("repeated DNS timeouts keep the slot held and recover after resolution", async () => {
  const limiter = createNetworkLimiter({ dnsInflightMax: 1, dnsTimeoutMs: 20 });
  for (let round = 0; round < 3; round += 1) {
    let releaseLookup;
    const held = limiter.resolve(
      `slow-${round}.test`,
      80,
      () =>
        new Promise((resolve) => {
          releaseLookup = resolve;
        }),
    );
    await assert.rejects(held, (error) => error.code === "dns_timeout");
    assert.equal(limiter.dnsActive, 1, "timed-out lookup still owns the slot");
    await assert.rejects(
      limiter.resolve(`blocked-${round}.test`, 80, async () => "93.184.216.34"),
      (error) => error.code === "dns_inflight_limit",
    );
    assert.equal(limiter.dnsTimedOut, round + 1);
    assert.equal(limiter.dnsRejected, round + 1);
    releaseLookup("93.184.216.34");
    await new Promise((resolve) => setTimeout(resolve, 5));
    assert.equal(limiter.dnsActive, 0);
    assert.equal(
      await limiter.resolve(
        `recovered-${round}.test`,
        80,
        async () => "93.184.216.34",
      ),
      "93.184.216.34",
    );
  }
});

test("the pinning proxy and route fetch draw from the same active limit", async () => {
  let releaseBody;
  let notifyStarted;
  const started = new Promise((resolve) => {
    notifyStarted = resolve;
  });
  const gate = new Promise((resolve) => {
    releaseBody = resolve;
  });
  const server = http.createServer(async (req, res) => {
    notifyStarted();
    res.writeHead(200, { "Content-Type": "text/plain" });
    res.write("x");
    await gate;
    res.end("done");
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const targetPort = server.address().port;
  const limiter = createNetworkLimiter({ maxActive: 1 });
  const proxy = await startPinningProxy({
    allowPrivate: true,
    allowedPorts: null,
    limiter,
  });
  try {
    const viaProxy = new Promise((resolve, reject) => {
      const req = http.request(
        {
          host: "127.0.0.1",
          port: proxy.port,
          path: `http://127.0.0.1:${targetPort}/slow`,
          headers: { host: `127.0.0.1:${targetPort}` },
        },
        (res) => {
          res.resume();
          res.on("end", resolve);
        },
      );
      req.on("error", reject);
      req.end();
    });
    await started;
    await assert.rejects(
      boundedRouteFetch(`http://127.0.0.1:${targetPort}/routed`, {
        limit: 1024,
        allowPrivate: true,
        allowedPorts: null,
        limiter,
      }),
      (error) => error.code === "request_limit",
    );
    releaseBody();
    await viaProxy;
    assert.equal(limiter.active, 0);
  } finally {
    if (releaseBody) releaseBody();
    await proxy.close();
    if (typeof server.closeAllConnections === "function") server.closeAllConnections();
    await new Promise((resolve) => server.close(resolve));
  }
});
