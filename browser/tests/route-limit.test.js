"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");

const {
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
} = require("../bridges/playwright-bridge");

test("the route guard has finite response and request body limits", () => {
  assert.ok(Number.isFinite(ROUTE_BODY_LIMIT));
  assert.ok(ROUTE_BODY_LIMIT > 0);
  assert.ok(Number.isFinite(ROUTE_REQUEST_LIMIT));
  assert.ok(ROUTE_REQUEST_LIMIT > 0);
  assert.equal(routeBodyAllowed(0), true);
  assert.equal(routeBodyAllowed(ROUTE_BODY_LIMIT), true);
  assert.equal(routeBodyAllowed(ROUTE_BODY_LIMIT + 1), false);
  assert.equal(routeBodyAllowed(Number.NaN), false);
});

test("the default route method policy is read-only GET/HEAD", () => {
  assert.deepEqual(ROUTE_ALLOWED_PORTS, [80, 443]);
  assert.ok(ROUTE_ALLOWED_METHODS);
  assert.equal(ROUTE_ALLOWED_METHODS.has("GET"), true);
  assert.equal(ROUTE_ALLOWED_METHODS.has("HEAD"), true);
  assert.equal(ROUTE_ALLOWED_METHODS.has("POST"), false);
  assert.equal(ROUTE_COOKIE_POLICY, "forward");
  assert.equal(ROUTE_MAX_ACTIVE, 64);
  assert.equal(ROUTE_DNS_INFLIGHT, 16);
});

test("an invalid body-limit setting fails closed instead of disabling the cap", () => {
  assert.equal(resolveRouteBodyLimit(undefined), 32 * 1024 * 1024);
  assert.equal(resolveRouteBodyLimit(""), 32 * 1024 * 1024);
  assert.equal(resolveRouteBodyLimit("1024"), 1024);
  assert.equal(resolvePositiveLimit(undefined, 1024 * 1024), 1024 * 1024);
  assert.equal(resolvePositiveLimit("2048", 1024), 2048);
  for (const bad of ["abc", "0", "-1", "NaN", "Infinity", "1e999"]) {
    assert.equal(resolveRouteBodyLimit(bad), null, bad);
    assert.equal(resolvePositiveLimit(bad, 1024), null, bad);
  }
});
