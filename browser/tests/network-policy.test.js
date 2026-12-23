"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");

const {
  browserAllowedMethods,
  browserAllowedPorts,
  browserCookiePolicy,
  createNetworkLimiter,
  methodAllowed,
  portAllowed,
  resolveAllowedMethods,
  resolveCookiePolicy,
  strictIsolation,
} = require("../lib/network-policy");

test("global strict isolation applies to the browser and cannot be shadowed by browser flags", () => {
  assert.equal(strictIsolation({ WEB_FORAGER_STRICT_ISOLATION: "1" }), true);
  assert.equal(
    strictIsolation({ WEB_FORAGER_BROWSER_STRICT_ISOLATION: "1" }),
    true,
  );
  assert.equal(
    strictIsolation({
      WEB_FORAGER_STRICT_ISOLATION: "1",
      WEB_FORAGER_BROWSER_STRICT_ISOLATION: "0",
      WEB_FORAGER_BROWSER_ALLOW_UNSAFE_CDP: "1",
    }),
    true,
  );
  assert.equal(strictIsolation({ WEB_FORAGER_STRICT_ISOLATION: "0" }), false);
  assert.equal(strictIsolation({}), false);
});

test("the target-port policy defaults to 80/443 and can be extended", () => {
  assert.deepEqual(browserAllowedPorts({}), [80, 443]);
  assert.deepEqual(
    browserAllowedPorts({ WEB_FORAGER_BROWSER_ALLOWED_PORTS: "8080, 8443" }),
    [8080, 8443],
  );
  assert.deepEqual(
    browserAllowedPorts({ WEB_FORAGER_BROWSER_ALLOWED_PORTS: "bogus" }),
    [80, 443],
  );
  assert.equal(portAllowed(443, [80, 443]), true);
  assert.equal(portAllowed(8080, [80, 443]), false);
  assert.equal(portAllowed(8080, null), true);
});

test("the cookie forwarding policy is explicit and fails closed on invalid values", () => {
  assert.equal(browserCookiePolicy({}), "forward");
  assert.equal(
    browserCookiePolicy({ WEB_FORAGER_BROWSER_COOKIE_POLICY: "strip" }),
    "strip",
  );
  assert.equal(
    browserCookiePolicy({ WEB_FORAGER_BROWSER_COOKIE_POLICY: "FORWARD" }),
    "forward",
  );
  assert.equal(resolveCookiePolicy("bogus"), null);
});

test("routed HTTP methods default to GET/HEAD and need explicit extension", () => {
  const defaults = browserAllowedMethods({});
  assert.equal(methodAllowed("GET", defaults), true);
  assert.equal(methodAllowed("HEAD", defaults), true);
  assert.equal(methodAllowed("POST", defaults), false);
  const withPost = browserAllowedMethods({
    WEB_FORAGER_BROWSER_ALLOW_METHODS: "POST, delete",
  });
  assert.ok(withPost);
  assert.equal(methodAllowed("POST", withPost), true);
  assert.equal(methodAllowed("DELETE", withPost), true);
  assert.equal(methodAllowed("GET", withPost), true);
  assert.equal(methodAllowed("PUT", withPost), false);
  for (const bad of ["CONNECT", "TRACE", "POST,CONNECT", ","]) {
    assert.equal(resolveAllowedMethods(bad), null, bad);
  }
});
