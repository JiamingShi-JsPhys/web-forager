"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");

const { playbookArgv, childEnv } = require("../mcp_server");

function gateOf(argv) {
  const index = argv.indexOf("--input-gate");
  return index === -1 ? "" : argv[index + 1];
}

test("browser_run always checks robots and passes the fail-closed gate", () => {
  const saved = process.env.WEB_FORAGER_INPUT_GATE;
  delete process.env.WEB_FORAGER_INPUT_GATE;
  try {
    const argv = playbookArgv({
      playbook: "page-read",
      url: "https://example.org/post",
    });
    assert.ok(argv.includes("--strict-robots"));
    assert.equal(gateOf(argv), "paranoid");
  } finally {
    if (saved === undefined) delete process.env.WEB_FORAGER_INPUT_GATE;
    else process.env.WEB_FORAGER_INPUT_GATE = saved;
  }
});

test("an operator gate override is passed through", () => {
  const saved = process.env.WEB_FORAGER_INPUT_GATE;
  process.env.WEB_FORAGER_INPUT_GATE = "strict";
  try {
    const argv = playbookArgv({ playbook: "page-read", url: "https://example.org" });
    assert.equal(gateOf(argv), "strict");
  } finally {
    if (saved === undefined) delete process.env.WEB_FORAGER_INPUT_GATE;
    else process.env.WEB_FORAGER_INPUT_GATE = saved;
  }
});

test("an invalid gate cannot weaken the default", () => {
  const saved = process.env.WEB_FORAGER_INPUT_GATE;
  process.env.WEB_FORAGER_INPUT_GATE = "nonsense";
  try {
    const argv = playbookArgv({ playbook: "page-read", url: "https://example.org" });
    assert.equal(gateOf(argv), "paranoid");
  } finally {
    if (saved === undefined) delete process.env.WEB_FORAGER_INPUT_GATE;
    else process.env.WEB_FORAGER_INPUT_GATE = saved;
  }
});


test("the browser child does not inherit unrelated secrets", () => {
  process.env.WF_TEST_SECRET = "sk-not-for-the-bridge";
  process.env.WEB_FORAGER_BROWSER_HEADFUL = "1";
  process.env.WEB_FORAGER_STRICT_ISOLATION = "1";
  try {
    const env = childEnv();
    assert.equal(env.WF_TEST_SECRET, undefined);
    assert.equal(env.WEB_FORAGER_BROWSER_HEADFUL, "1");
    assert.equal(env.WEB_FORAGER_STRICT_ISOLATION, "1");
    assert.equal(env.WEB_FORAGER_ALLOW_PRIVATE, "");
    assert.ok(env.PATH !== undefined || env.Path !== undefined);
  } finally {
    delete process.env.WF_TEST_SECRET;
    delete process.env.WEB_FORAGER_BROWSER_HEADFUL;
    delete process.env.WEB_FORAGER_STRICT_ISOLATION;
  }
});

test("browser_run rejects a playbook outside the MCP list", async () => {
  const { callTool } = require("../mcp_server");
  const response = await callTool("browser_run", { playbook: "page-read" });
  const payload = JSON.parse(response.content[0].text);
  assert.equal(payload.ok, false);
  assert.equal(payload.error.code, "argument");
});

test("browser_run concurrency is bounded", () => {
  const { takeRunSlot, releaseRunSlot } = require("../mcp_server");
  assert.equal(takeRunSlot(), true);
  assert.equal(takeRunSlot(), true);
  assert.equal(takeRunSlot(), false, "the third run is refused");
  releaseRunSlot();
  releaseRunSlot();
  assert.equal(takeRunSlot(), true);
  releaseRunSlot();
});
