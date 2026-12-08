"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");

const { playbookArgv } = require("../mcp_server");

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
