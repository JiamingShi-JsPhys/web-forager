"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const {
  assertPublicUrl,
  isPublicRequestUrl,
  isBlockedIp,
  resolvePublicAddress,
} = require("../lib/netguard");
const { createNetworkLimiter } = require("../lib/network-policy");

test("private, loopback and metadata addresses are blocked", () => {
  for (const ip of [
    "127.0.0.1",
    "10.1.2.2",
    "172.16.0.1",
    "192.168.1.1",
    "169.254.169.254",
    "100.64.0.1",
    "0.0.0.0",
    "::1",
    "::ffff:127.0.0.1",
    "fc00::1",
    "fec0::1",
    "fec0:0:0:0:0:0:0:1",
    "0:0:0:0:0:0:0:1",
    "0:0:0:0:0:ffff:127.0.0.1",
    "fe80::1",
  ]) {
    assert.equal(isBlockedIp(ip), true, `${ip} should be blocked`);
  }
});

test("public addresses pass", () => {
  assert.equal(isBlockedIp("8.8.8.8"), false);
  assert.equal(isBlockedIp("2001:4860:4860::8888"), false);
});

test("navigation to a private literal throws an actor error", async () => {
  await assert.rejects(
    () => assertPublicUrl("http://169.254.169.254/latest/meta-data/", { allowPrivate: false }),
    (error) => error.code === "unsafe_url",
  );
});

test("localhost names are refused", async () => {
  for (const url of ["http://localhost:9222/", "http://box.local/", "http://api.internal/"]) {
    await assert.rejects(() => assertPublicUrl(url, { allowPrivate: false }));
  }
});

test("a decimal IPv4 spelling is normalised before the check", async () => {
  // WHATWG URL turns http://2130706433/ into http://127.0.0.1/.
  await assert.rejects(() => assertPublicUrl("http://2130706433/", { allowPrivate: false }));
});

test("non-http schemes are refused for navigation", async () => {
  await assert.rejects(
    () => assertPublicUrl("file:///C:/Windows/win.ini", { allowPrivate: false }),
    (error) => error.code === "unsafe_url",
  );
});

test("subresources may use data: and blob: without a host check", async () => {
  assert.equal(await isPublicRequestUrl("data:image/png;base64,AAAA", { allowPrivate: false }), true);
  assert.equal(await isPublicRequestUrl("blob:https://example.org/abc", { allowPrivate: false }), true);
});

test("allowPrivate opts out for intranet targets", async () => {
  await assertPublicUrl("http://127.0.0.1:8080/", { allowPrivate: true });
  assert.equal(await isPublicRequestUrl("http://127.0.0.1:8080/", { allowPrivate: true }), true);
});

test("guarded navigation blocks a private target before the backend runs", async () => {
  const { guardedGoto } = require("../lib/safety");
  let called = false;
  const ctx = {
    options: { minInterval: 0, allowPrivate: false },
    compliance: { checks: [] },
    trace: [],
    lastActionAt: 0,
    sleep: async () => {},
    backend: {
      async goto() {
        called = true;
        return { url: "http://127.0.0.1/" };
      },
    },
  };
  await assert.rejects(
    () => guardedGoto(ctx, "http://127.0.0.1/"),
    (error) => error.code === "unsafe_url",
  );
  assert.equal(called, false);
});

test("IPv6-mapped loopback is blocked after URL normalisation", async () => {
  // WHATWG URL rewrites [::ffff:127.0.0.1] to [::ffff:7f00:1]; both spellings
  // and the deprecated compatible form must be refused, not just the dotted
  // literal that isBlockedIp happens to understand.
  for (const url of [
    "http://[::ffff:127.0.0.1]/",
    "http://[::ffff:7f00:1]/",
    "http://[::127.0.0.1]/",
  ]) {
    assert.equal(await isPublicRequestUrl(url, { allowPrivate: false }), false, url);
    await assert.rejects(
      () => assertPublicUrl(url, { allowPrivate: false }),
      (error) => error.code === "unsafe_url",
    );
  }
});

test("an unresolvable host is refused instead of allowed", async () => {
  assert.equal(await isPublicRequestUrl("http://does-not-resolve.invalid/"), false);
  await assert.rejects(
    () => assertPublicUrl("http://does-not-resolve.invalid/"),
    (error) => error.code === "unsafe_url",
  );
});

test("IPv6 transition and special ranges are blocked", () => {
  for (const ip of [
    "2001:0:4136:e378:8000:63bf:3fff:fdd2", // Teredo
    "2001:2::1", // benchmarking
    "2001:10::1", // ORCHID
    "2001:20::1", // ORCHIDv2
    "2001::1", // compressed Teredo/2001::/23
    "2001::",
    "2001:0::1",
    "2001:1::3",
    "2001:db8::1", // documentation
    "2002:7f00:1::", // 6to4
    "3fff::1", // documentation (3fff::/20)
    "5f00::1", // reserved 4000::/3
    "100::1", // discard-only
    "100:0:0:1::1", // dummy IPv6 prefix 100:0:0:1::/64
    "64:ff9b::7f00:1", // NAT64
    "64:ff9b:1::1", // local-use NAT64
  ]) {
    assert.equal(isBlockedIp(ip), true, ip);
  }
  for (const ip of ["2001:4860:4860::8888", "2606:4700:4700::1111"]) {
    assert.equal(isBlockedIp(ip), false, ip);
  }
});

test("IANA IPv6 special registry fixture is blocked on every Browser path", async () => {
  const fixture = JSON.parse(
    fs.readFileSync(
      path.join(__dirname, "..", "..", "tests", "fixtures", "iana_ipv6_special_2025-04.json"),
      "utf8",
    ),
  );
  const entries = [...fixture.blocked, ...fixture.reserved_not_iana_special];
  for (const entry of entries) {
    assert.equal(isBlockedIp(entry.sample), true, `${entry.cidr} ${entry.name}`);
    assert.equal(
      await resolvePublicAddress(entry.sample, 443, { allowPrivate: false }),
      null,
      entry.cidr,
    );
    assert.equal(
      await isPublicRequestUrl(`http://[${entry.sample}]/`, { allowPrivate: false }),
      false,
      entry.cidr,
    );
    await assert.rejects(
      () => assertPublicUrl(`http://[${entry.sample}]/`, { allowPrivate: false }),
      (error) => error.code === "unsafe_url",
      entry.cidr,
    );
  }
  for (const address of fixture.public_controls) {
    assert.equal(isBlockedIp(address), false, address);
  }
});

test("netguard resolutions use the shared DNS limiter and fail closed when full", async () => {
  const limiter = createNetworkLimiter({ dnsInflightMax: 1 });
  let releaseHeld;
  const held = limiter.resolve(
    "held-limiter.test",
    0,
    () => new Promise((resolve) => { releaseHeld = resolve; }),
  );
  await assert.rejects(
    resolvePublicAddress("netguard-limiter.invalid", 80, { limiter }),
    (error) => error.code === "dns_inflight_limit",
  );
  assert.equal(
    await isPublicRequestUrl("http://netguard-limiter.invalid/", {
      allowPrivate: false,
      limiter,
    }),
    false,
  );
  releaseHeld("93.184.216.34");
  await held;
  assert.equal(limiter.dnsActive, 0);
});

test("boolean option strings are parsed, not coerced with Boolean()", async () => {
  const savedStrict = process.env.WEB_FORAGER_STRICT_ISOLATION;
  const savedPrivate = process.env.WEB_FORAGER_ALLOW_PRIVATE;
  try {
    delete process.env.WEB_FORAGER_STRICT_ISOLATION;
    delete process.env.WEB_FORAGER_ALLOW_PRIVATE;
    assert.equal(
      await resolvePublicAddress("127.0.0.1", 80, { allowPrivate: "false" }),
      null,
    );
    assert.equal(
      await isPublicRequestUrl("http://127.0.0.1/", { allowPrivate: "false" }),
      false,
    );
    await assert.rejects(
      () => assertPublicUrl("http://127.0.0.1/", { allowPrivate: "false" }),
      (error) => error.code === "unsafe_url",
    );
    assert.equal(
      await resolvePublicAddress("127.0.0.1", 80, { allowPrivate: "yes" }),
      "127.0.0.1",
    );
    process.env.WEB_FORAGER_STRICT_ISOLATION = "1";
    assert.equal(
      await resolvePublicAddress("127.0.0.1", 80, { allowPrivate: "false" }),
      null,
    );
  } finally {
    if (savedStrict === undefined) delete process.env.WEB_FORAGER_STRICT_ISOLATION;
    else process.env.WEB_FORAGER_STRICT_ISOLATION = savedStrict;
    if (savedPrivate === undefined) delete process.env.WEB_FORAGER_ALLOW_PRIVATE;
    else process.env.WEB_FORAGER_ALLOW_PRIVATE = savedPrivate;
  }
});

test("strict isolation rejects an allow-private opt-in in netguard", async () => {
  const savedStrict = process.env.WEB_FORAGER_STRICT_ISOLATION;
  const savedPrivate = process.env.WEB_FORAGER_ALLOW_PRIVATE;
  try {
    process.env.WEB_FORAGER_STRICT_ISOLATION = "1";
    delete process.env.WEB_FORAGER_ALLOW_PRIVATE;
    await assert.rejects(
      resolvePublicAddress("127.0.0.1", 80, { allowPrivate: true }),
      /conflicts/,
    );
    await assert.rejects(
      isPublicRequestUrl("http://127.0.0.1/", { allowPrivate: true }),
      /conflicts/,
    );
    process.env.WEB_FORAGER_ALLOW_PRIVATE = "yes";
    await assert.rejects(
      resolvePublicAddress("127.0.0.1", 80),
      /conflicts/,
    );
    await assert.rejects(
      assertPublicUrl("http://127.0.0.1/"),
      /conflicts/,
    );
  } finally {
    if (savedStrict === undefined) delete process.env.WEB_FORAGER_STRICT_ISOLATION;
    else process.env.WEB_FORAGER_STRICT_ISOLATION = savedStrict;
    if (savedPrivate === undefined) delete process.env.WEB_FORAGER_ALLOW_PRIVATE;
    else process.env.WEB_FORAGER_ALLOW_PRIVATE = savedPrivate;
  }
});
