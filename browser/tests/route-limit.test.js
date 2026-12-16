"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");

const {
  routeBodyAllowed,
  resolveRouteBodyLimit,
  ROUTE_BODY_LIMIT,
} = require("../bridges/playwright-bridge");

test("the route guard has a finite response-body limit", () => {
  assert.ok(Number.isFinite(ROUTE_BODY_LIMIT));
  assert.ok(ROUTE_BODY_LIMIT > 0);
  assert.equal(routeBodyAllowed(0), true);
  assert.equal(routeBodyAllowed(ROUTE_BODY_LIMIT), true);
  assert.equal(routeBodyAllowed(ROUTE_BODY_LIMIT + 1), false);
  assert.equal(routeBodyAllowed(Number.NaN), false);
});


test("an invalid body-limit setting fails closed instead of disabling the cap", () => {
  assert.equal(resolveRouteBodyLimit(undefined), 32 * 1024 * 1024);
  assert.equal(resolveRouteBodyLimit(""), 32 * 1024 * 1024);
  assert.equal(resolveRouteBodyLimit("1024"), 1024);
  for (const bad of ["abc", "0", "-1", "NaN", "Infinity", "1e999"]) {
    assert.equal(resolveRouteBodyLimit(bad), null, bad);
  }
});
