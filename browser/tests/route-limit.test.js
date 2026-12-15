"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");

const {
  routeBodyAllowed,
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
